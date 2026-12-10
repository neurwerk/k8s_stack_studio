"use client";

import { useLocale, useTranslations } from "next-intl";
import { Fragment, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Check, ChevronDown, ChevronUp, Copy } from "lucide-react";
import { FAILURE_TYPES, LOG_LEVELS, fetchLogs } from "@/lib/api/logs";
import { useIsOpensearchAdmin } from "@/lib/auth/roles";
import type { FailureType, LogEntry, LogLevel, LogsFilter } from "@/lib/api/logs";

const PAGE_SIZE = 100;
const MAX_RESULTS = 10_000;

const LEVEL_COLORS: Record<LogLevel, string> = {
  TRACE: "badge-ghost",
  DEBUG: "badge-ghost",
  INFO: "badge-info",
  WARNING: "badge-warning",
  ERROR: "badge-error",
  FATAL: "badge-error",
  UNKNOWN: "badge-outline",
};

function localTime(value?: string): string {
  if (!value) return "";
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, -1);
}

function timestamp(value: string): string {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/i.test(value)) {
    throw new Error("Use timestamps with a timezone for start and end.");
  }
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) throw new Error("invalid");
  const day = Number(value.slice(8, 10));
  const month = Number(value.slice(5, 7));
  const year = Number(value.slice(0, 4));
  const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (year < 1 || day < 1 || day > days || Number(value.slice(11, 13)) > 23) {
    throw new Error("Invalid log date.");
  }
  return date.toISOString();
}

function formatLog(value: string): string {
  try {
    return JSON.stringify(JSON.parse(value), null, 2);
  } catch {
    return value;
  }
}

function formatLogTimestamp(value: string, formatter: Intl.DateTimeFormat | null): string {
  if (!formatter) return value;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? formatter.format(date) : value;
}

function readFilters(params: URLSearchParams): { filter: LogsFilter; error: string | null } {
  const pageValue = params.get("page");
  const page = pageValue === null ? 1 : Number(pageValue);
  const offset = (page - 1) * PAGE_SIZE;
  const filter: LogsFilter = {
    q: params.get("q") || undefined,
    namespace: params.get("namespace") || undefined,
    pod: params.get("pod") || undefined,
    size: PAGE_SIZE,
    offset,
  };
  if (!Number.isSafeInteger(page) || page < 1 || offset >= MAX_RESULTS) {
    return { filter, error: "badPage" };
  }
  try {
    if (params.has("start") || params.has("end")) {
      filter.start = timestamp(params.get("start") ?? "");
      filter.end = timestamp(params.get("end") ?? "");
    } else if (params.has("at")) {
      const raw = params.get("at") ?? "";
      const at = Number(raw);
      if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw) || !Number.isFinite(at)) {
        throw new Error("Invalid alert timestamp.");
      }
      filter.start = timestamp(new Date((at - 600) * 1000).toISOString());
      filter.end = timestamp(new Date((at + 300) * 1000).toISOString());
    }
    if (filter.start && filter.end && Date.parse(filter.start) >= Date.parse(filter.end)) {
      throw new Error("order");
    }
    const level = params.get("level");
    const failureType = params.get("failure_type");
    let invalidFilter = false;
    if (level === null || LOG_LEVELS.some((value) => value === level)) {
      filter.level = (level ?? undefined) as LogLevel | undefined;
    } else {
      invalidFilter = true;
    }
    if (failureType === null || Object.hasOwn(FAILURE_TYPES, failureType)) {
      filter.failure_type = (failureType ?? undefined) as FailureType | undefined;
    } else {
      invalidFilter = true;
    }
    if (invalidFilter) {
      return {
        filter,
        error: "badFilter",
      };
    }
    return { filter, error: null };
  } catch {
    return {
      filter,
      error: "badTime",
    };
  }
}

export default function LogsPage() {
  const t = useTranslations("logs");
  return (
    <Suspense fallback={<div className="p-6">{t("loading")}</div>}>
      <LogsRoute />
    </Suspense>
  );
}

function LogsRoute() {
  const params = useSearchParams();
  return <LogsView key={params.toString()} queryString={params.toString()} />;
}

function LogsView({ queryString }: { queryString: string }) {
  const t = useTranslations("logs");
  const locale = useLocale();
  const router = useRouter();
  const [initial] = useState(() => readFilters(new URLSearchParams(queryString)));
  const isOpensearchAdmin = useIsOpensearchAdmin();
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(initial.error);
  const [q, setQ] = useState(initial.filter.q ?? "");
  const [namespace, setNamespace] = useState(initial.filter.namespace ?? "");
  const [pod, setPod] = useState(initial.filter.pod ?? "");
  const [start, setStart] = useState(localTime(initial.filter.start));
  const [end, setEnd] = useState(localTime(initial.filter.end));
  const [level, setLevel] = useState<LogLevel | "">(initial.filter.level ?? "");
  const [failureType, setFailureType] = useState<FailureType | "">(
    initial.filter.failure_type ?? "",
  );
  const [expandedRows, setExpandedRows] = useState<Set<number>>(new Set());
  const [copiedRow, setCopiedRow] = useState<number | null>(null);
  const [timeZone, setTimeZone] = useState<string | null>(null);
  useEffect(() => {
    setTimeZone(Intl.DateTimeFormat().resolvedOptions().timeZone);
  }, []);
  const logTimeFormatter = useMemo(
    () => timeZone ? new Intl.DateTimeFormat(locale, {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    }) : null,
    [locale, timeZone],
  );
  const page = Math.floor((initial.filter.offset ?? 0) / PAGE_SIZE) + 1;
  const lastVisibleEntry = Math.min(page * PAGE_SIZE, total);
  const pageCount = Math.max(1, Math.min(Math.ceil(total / PAGE_SIZE), MAX_RESULTS / PAGE_SIZE));
  const canGoNext = page < pageCount;

  const toggleRow = (i: number) => {
    setExpandedRows((prev) => {
      const next = new Set(prev);
      if (next.has(i)) {
        next.delete(i);
      } else {
        next.add(i);
      }
      return next;
    });
  };

  const load = useCallback((filter: LogsFilter) => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchLogs(filter)
      .then((data) => {
        if (!cancelled) {
          setEntries(data.hits);
          setTotal(data.total);
        }
      })
      .catch(() => {
        if (!cancelled) setError("loadFailed");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Validate URL bounds before any authorized search.
  useEffect(() => {
    if (isOpensearchAdmin && !initial.error) return load(initial.filter);
    setLoading(false);
  }, [isOpensearchAdmin, initial, load]);

  const search = () => {
    try {
      if (
        Boolean(start) !== Boolean(end) ||
        (initial.error === "badTime" && (!start || !end))
      ) {
        throw new Error("both");
      }
      const filter: LogsFilter = {
        q: q || undefined,
        namespace: namespace || undefined,
        pod: pod || undefined,
        size: PAGE_SIZE,
      };
      filter.level = level || undefined;
      filter.failure_type = failureType || undefined;
      if (start && end) {
        // Keep the exact linked instant across daylight-saving clock changes.
        filter.start =
          start === localTime(initial.filter.start)
            ? initial.filter.start
            : new Date(start).toISOString();
        filter.end =
          end === localTime(initial.filter.end) ? initial.filter.end : new Date(end).toISOString();
        if (!filter.start || !filter.end || Date.parse(filter.start) >= Date.parse(filter.end)) {
          throw new Error("order");
        }
      }
      const params = new URLSearchParams();
      for (const key of [
        "namespace",
        "pod",
        "q",
        "start",
        "end",
        "level",
        "failure_type",
      ] as const) {
        const value = filter[key];
        if (value) params.set(key, value);
      }
      if (params.toString() === queryString) load(filter);
      else router.replace(`/logs${params.size ? `?${params.toString()}` : ""}`, { scroll: false });
    } catch (err) {
      setError(err instanceof Error && (err.message === "order" || err.message === "both") ? err.message : "invalid");
    }
  };

  const goToPage = (nextPage: number) => {
    const nextParams = new URLSearchParams(queryString);
    if (nextPage === 1) nextParams.delete("page");
    else nextParams.set("page", String(nextPage));
    router.replace(`/logs${nextParams.size ? `?${nextParams.toString()}` : ""}`, {
      scroll: false,
    });
  };

  if (!isOpensearchAdmin) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="alert alert-error max-w-md flex-col p-6 text-center text-sm">
          <p className="font-semibold">{t("denied")}</p>
          <p className="mt-1">
            {t("role")}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[1600px] p-4 sm:p-6">
      <div className="mb-6 flex items-center justify-between">
        <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
        <span className="text-sm text-muted-foreground">
          {loading
            ? t("loading")
            : total === 0
              ? t("zero")
              : t("entries", { first: (page - 1) * PAGE_SIZE + 1, last: lastVisibleEntry, total })}
        </span>
      </div>

      <p className="mb-4 text-sm text-muted-foreground">
        {t("intro")}
      </p>
      {/* Filter bar */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          search();
        }}
        className="card mb-4 space-y-3 border border-border bg-card p-4 sm:p-6"
      >
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(16rem,2fr)_minmax(10rem,1fr)_minmax(10rem,1fr)_minmax(9rem,1fr)_minmax(11rem,1fr)]">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("query")}
            <input
              type="text"
              placeholder={t("example")}
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
              }}
              className="input input-bordered w-full bg-base-100 text-sm"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("namespace")}
            <input
              type="text"
              placeholder={t("namespaceHint")}
              value={namespace}
              onChange={(e) => {
                setNamespace(e.target.value);
              }}
              className="input input-bordered w-full bg-base-100 text-sm"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("pod")}
            <input
              type="text"
              placeholder={t("podHint")}
              value={pod}
              onChange={(e) => {
                setPod(e.target.value);
              }}
              className="input input-bordered w-full bg-base-100 text-sm"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("level")}
            <select
              value={level}
              onChange={(e) => {
                setLevel(e.target.value as LogLevel | "");
              }}
              className="select select-bordered w-full bg-base-100 text-sm"
            >
              <option value="">{t("allLevels")}</option>
              {LOG_LEVELS.map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("failure")}
            <select
              value={failureType}
              onChange={(e) => {
                setFailureType(e.target.value as FailureType | "");
              }}
              className="select select-bordered w-full bg-base-100 text-sm"
            >
              <option value="">{t("allTypes")}</option>
              {Object.keys(FAILURE_TYPES).map((value) => (
                <option key={value} value={value}>
                  {t(value)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(14rem,18rem)_minmax(14rem,18rem)_auto]">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("from")}
            <input
              type="datetime-local"
              step="0.001"
              value={start}
              onChange={(e) => {
                setStart(e.target.value);
              }}
              className="input input-bordered max-w-full bg-base-100 text-sm"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("to")}
            <input
              type="datetime-local"
              step="0.001"
              value={end}
              onChange={(e) => {
                setEnd(e.target.value);
              }}
              className="input input-bordered max-w-full bg-base-100 text-sm"
            />
          </label>
          <button
            type="submit"
            className="btn btn-primary w-fit self-end justify-self-start"
          >
            {t("search")}
          </button>
        </div>
      </form>

      {error && (
        <div className="alert alert-error mb-4 text-sm" role="alert">
          {t(error)}
        </div>
      )}

      {/* Log table */}
      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="table w-full min-w-[1000px] table-fixed text-left text-sm">
          <colgroup>
            <col className="w-48" />
            <col className="w-28" />
            <col className="w-40" />
            <col className="w-40" />
            <col className="w-56" />
            <col />
          </colgroup>
          <thead className="border-b border-border bg-muted/50 text-xs uppercase text-muted-foreground">
            <tr>
              <th className="px-3 py-2">
                <span className="block">{t("time")}</span>
                {timeZone && (
                  <span className="block truncate font-normal normal-case" title={timeZone}>
                    {timeZone}
                  </span>
                )}
              </th>
              <th className="whitespace-nowrap px-3 py-2">{t("level")}</th>
              <th className="whitespace-nowrap px-3 py-2">{t("failure")}</th>
              <th className="px-3 py-2">{t("namespace")}</th>
              <th className="px-3 py-2">{t("pod")}</th>
              <th className="px-3 py-2">{t("log")}</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry, i) => {
              const expanded = expandedRows.has(i);
              const entryLevel = entry.level ?? "UNKNOWN";
              return (
                <Fragment key={`${entry.index}-${entry.timestamp}-${i}`}>
                  <tr className={expanded ? "bg-muted/30" : "border-b border-border"}>
                    <td className="whitespace-nowrap px-3 py-1.5 align-top font-mono text-xs text-muted-foreground" title={entry.timestamp}>
                      {formatLogTimestamp(entry.timestamp, logTimeFormatter)}
                    </td>
                    <td className="px-3 py-1.5 align-top text-xs">
                      <span
                         className={`badge badge-sm font-medium ${LEVEL_COLORS[entryLevel]}`}
                      >
                        {entryLevel}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-3 py-1.5 align-top text-xs">
                       <span className="badge badge-ghost badge-sm text-muted-foreground">
                        {entry.failure_type ? t(entry.failure_type) : t("unclassified")}
                      </span>
                    </td>
                    <td className="truncate px-3 py-1.5 align-top text-xs" title={entry.namespace}>
                      {entry.namespace || "—"}
                    </td>
                    <td
                      className="truncate px-3 py-1.5 align-top font-mono text-xs"
                      title={entry.pod}
                    >
                      {entry.pod || "—"}
                    </td>
                    <td className="px-3 py-1.5 font-mono text-xs">
                      <button
                        type="button"
                        onClick={() => {
                          toggleRow(i);
                        }}
                        className="flex w-full items-center gap-2 rounded text-left text-muted-foreground hover:text-foreground"
                        aria-expanded={expanded}
                      >
                        <span className="min-w-0 flex-1 truncate text-foreground">{entry.log}</span>
                        {expanded ? (
                          <ChevronUp className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                        ) : (
                          <ChevronDown className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                        )}
                      </button>
                    </td>
                  </tr>
                  {expanded && (
                    <tr className="border-b border-border bg-muted/20">
                      <td colSpan={6} className="p-3">
                        <div className="rounded-md border border-border bg-background p-4">
                          <div className="mb-3 grid gap-2 text-xs text-muted-foreground sm:grid-cols-2 xl:grid-cols-4">
                            <div>
                              <span className="font-medium text-foreground">{t("timeLabel")}</span>{" "}
                              {entry.timestamp}
                            </div>
                            <div className="break-all">
                              <span className="font-medium text-foreground">{t("namespaceLabel")}</span>{" "}
                              {entry.namespace || "—"}
                            </div>
                            <div className="break-all">
                              <span className="font-medium text-foreground">{t("podLabel")}</span>{" "}
                              {entry.pod || "—"}
                            </div>
                            <div className="break-all">
                              <span className="font-medium text-foreground">{t("container")}</span>{" "}
                              {entry.container || "—"}
                            </div>
                          </div>
                          <div className="mb-2 flex items-center justify-between gap-3">
                            <span className="text-xs font-medium text-muted-foreground">
                              {t("full")}
                            </span>
                            <button
                              type="button"
                              onClick={() => {
                                void navigator.clipboard
                                  .writeText(entry.log)
                                  .then(() => {
                                    setCopiedRow(i);
                                  })
                                  .catch(() => {
                                    setCopiedRow(null);
                                  });
                              }}
                               className="btn btn-outline btn-xs gap-1.5"
                            >
                              {copiedRow === i ? (
                                <Check className="h-3.5 w-3.5" aria-hidden="true" />
                              ) : (
                                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                              )}
                              {copiedRow === i ? t("copied") : t("copy")}
                            </button>
                          </div>
                           <pre className="max-h-[32rem] overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--code-background)] p-3 font-mono text-xs leading-relaxed text-[var(--code-foreground)]">
                            {formatLog(entry.log)}
                          </pre>
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
            {!loading && entries.length === 0 && (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-muted-foreground">
                  {t("empty")}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="mt-4 flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => {
            goToPage(page - 1);
          }}
          disabled={loading || page === 1}
           className="btn btn-outline btn-sm"
        >
          {t("previous")}
        </button>
        <span className="text-sm text-muted-foreground">{t("page", { page, total: pageCount })}</span>
        <button
          type="button"
          onClick={() => {
            goToPage(page + 1);
          }}
          disabled={loading || !canGoNext}
           className="btn btn-outline btn-sm"
        >
          {t("next")}
        </button>
      </div>
    </div>
  );
}
