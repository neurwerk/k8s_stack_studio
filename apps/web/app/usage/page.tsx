"use client";

import { useLocale, useTranslations } from "next-intl";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import {
  Bar, BarChart, CartesianGrid, Rectangle, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

import { fetchUser } from "@/lib/api/admin";
import { AccountingValue } from "@/components/accounting-value";
import { GatewayClassificationFilters } from "@/components/gateway-filters";
import type { GatewayFilters } from "@/lib/api/gateway-metadata";
import { fetchAllDailyUsage, fetchUsagePeople, fetchUsageSources, fetchUserDailyUsage } from "@/lib/api/usage";
import type { InspectionCounts, InspectionReport, UsageByEvidence, UsageDateRange, UsageKind, UsagePeople, UsagePeriod, UsageSources, UsageSource, UsagePersonSources, UserDailyUsage } from "@/lib/api/usage";
import { useCurrentUserId, useHasRole, useIsKeycloakAdmin } from "@/lib/auth/roles";
import { modelColors, modelTrend, presetRange, rankModels, usageBarWidth, usageSummary, validRange } from "@/lib/usage-dashboard";
import type { PersonMetric, UsagePreset } from "@/lib/usage-dashboard";

const panel = "card min-w-0 border border-border bg-card p-4 sm:p-6";
const control = "select select-bordered min-w-0 bg-base-100 text-sm";

type RecordedIdentity = Pick<UsageByEvidence, "identity_source" | "identity_assurance" | "identity_mode" | "credential_kind">;
const inspectionOutcomes = ["blocked", "validated", "failed", "incomplete", "interrupted"] as const;

function providerOnly(row: RecordedIdentity) {
  return row.identity_source === "github-account" && row.identity_assurance === "provider-attributed" && row.identity_mode === "provider";
}

interface UsageResult {
  key: string;
  range: UsageDateRange;
  usage: UserDailyUsage;
  people: UsagePeople | null;
  sources: UsageSources;
}

const appLabels = new Map<string, string>([
  ["open-webui", "Open WebUI"], ["openwebui", "Open WebUI"], ["librechat", "LibreChat"],
  ["studio", "Studio"], ["agentgateway", "AgentGateway"],
  ["dify", "Dify"],
]);

export default function UsagePage() {
  const t = useTranslations("usage");
  const userId = useCurrentUserId();
  const isAdmin = useHasRole("langfuse-admin");
  const canReadNames = useIsKeycloakAdmin();
  if (!userId) return <p className="p-6 text-sm text-muted-foreground">{t("loading")}</p>;
  return <UsageDashboard key={`${userId}:${String(isAdmin)}`} userId={userId} isAdmin={isAdmin} canReadNames={canReadNames} />;
}

function UsageDashboard({ userId, isAdmin, canReadNames }: {
  userId: string; isAdmin: boolean; canReadNames: boolean;
}) {
  const t = useTranslations("usage");
  const locale = useLocale();
  const billing = useTranslations("gatewayFilters");
  function count(value: number): string {
    return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
  }

  function dollars(value: number): string {
    return new Intl.NumberFormat(locale, {
      style: "currency", currency: "USD", maximumFractionDigits: 4,
    }).format(value);
  }

  function dayLabel(value: string): string {
    return new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", timeZone: "UTC" })
      .format(new Date(`${value}T00:00:00Z`));
  }

  function sourceLabel(source: UsageSource): string {
    if (source.kind === "app") return source.id ? appLabels.get(source.id) ?? source.id : t("unknownApp");
    return source.name ?? (source.id ? t("keyId", { id: source.id }) : t("noSource"));
  }

  const [selected, setSelected] = useState(isAdmin ? "all" : userId);
  const [kind, setKind] = useState<UsageKind>("llm");
  const callsLabel = kind === "mcp" ? t("calls") : t("llmRecords");
  const [range, setRange] = useState<UsageDateRange>();
  const [preset, setPreset] = useState<UsagePreset>("month");
  const [draftStart, setDraftStart] = useState("");
  const [draftEnd, setDraftEnd] = useState("");
  const [metric, setMetric] = useState<PersonMetric>("cost_usd");
  const [modelMetric, setModelMetric] = useState<PersonMetric>("cost_usd");
  const [originMetric, setOriginMetric] = useState<PersonMetric>("cost_usd");
  const [trendMetric, setTrendMetric] = useState<PersonMetric>("cost_usd");
  const [refresh, setRefresh] = useState(0);
  const [result, setResult] = useState<UsageResult>();
  const [names, setNames] = useState<Record<string, string>>({});
  const [identities, setIdentities] = useState<Record<string, "human" | "service">>({});
  const [directory, setDirectory] = useState<UsagePersonSources[]>([]);
  const [personLimit, setPersonLimit] = useState(20);
  const [expandedPerson, setExpandedPerson] = useState<string | null>(null);
  const resolvedProfiles = useRef(new Set<string>());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dateError, setDateError] = useState<string | null>(null);
  const [filters, setFilters] = useState<GatewayFilters>({});
  const key = JSON.stringify([selected, range?.start, range?.end, filters, refresh, kind]);
  const shown = result?.key === key ? result : undefined;
  const ranked = useMemo(() => [...(shown?.sources.people ?? [])].sort((a, b) =>
    (b.total[metric] ?? 0) - (a.total[metric] ?? 0) || (a.user_id ?? "").localeCompare(b.user_id ?? "")), [shown?.sources.people, metric]);
  const visiblePeople = useMemo(() => selected === "all" ? ranked.slice(0, personLimit) : ranked,
    [ranked, personLimit, selected]);

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        const getDaily = (bounds?: UsageDateRange) => selected === "all"
          ? fetchAllDailyUsage(bounds, controller.signal, filters, kind)
          : fetchUserDailyUsage(selected, bounds, controller.signal, filters, kind);
        let usage = await getDaily(range);
        const bounds = range ?? presetRange(usage.today, "month");
        if (usage.start_date !== bounds.start || usage.end_date !== bounds.end) {
          usage = await getDaily(bounds);
        }
        const [people, sources] = await Promise.all([
          isAdmin ? fetchUsagePeople(bounds, controller.signal, filters, kind) : Promise.resolve(null),
          fetchUsageSources(selected === "all" ? null : selected, bounds, controller.signal, filters, kind),
        ]);
        if (controller.signal.aborted) return;
        setResult({ key, range: bounds, usage, people, sources });
        if (selected === "all") setDirectory(sources.people);
        setDraftStart(bounds.start);
        setDraftEnd(bounds.end);
      } catch {
        if (!controller.signal.aborted) setError("loadFailed");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => { controller.abort(); };
  }, [selected, range, isAdmin, key, filters, kind]);

  useEffect(() => { resolvedProfiles.current.clear(); }, [refresh, canReadNames]);

  useEffect(() => {
    if (!canReadNames) return;
    const controller = new AbortController();
    const ids = [...new Set([
      ...visiblePeople.map((item) => item.user_id).filter((id): id is string => id !== null),
      ...(selected !== "all" ? [selected] : []),
    ])].filter((id) => !id.startsWith("gh:") && !resolvedProfiles.current.has(id));
    const resolve = async () => {
      for (let index = 0; index < ids.length; index += 4) {
        const found: Record<string, string> = {};
        const kinds: Record<string, "human" | "service"> = {};
        const users = await Promise.allSettled(ids.slice(index, index + 4).map((id) =>
          fetchUser(id, controller.signal)));
        if (controller.signal.aborted) return;
        users.forEach((item) => {
          if (item.status === "fulfilled") {
            const user = item.value;
            found[user.id] = [user.firstName, user.lastName].filter(Boolean).join(" ") || user.username;
            kinds[user.id] = user.serviceAccountClientId ? "service" : "human";
            resolvedProfiles.current.add(user.id);
          }
        });
        setNames((previous) => ({ ...previous, ...found }));
        setIdentities((previous) => ({ ...previous, ...kinds }));
      }
    };
    void resolve();
    return () => { controller.abort(); };
  }, [canReadNames, visiblePeople, selected]);

  const today = shown?.usage.today ?? result?.usage.today;
  const people = shown?.people?.users ?? [];
  const summary = shown ? usageSummary(shown.usage) : null;
  const colors = modelColors(summary?.models.map((model) => model.model) ?? []);
  const trend = shown && summary
    ? modelTrend(shown.usage, summary.models.map((model) => model.model), trendMetric)
    : [];
  const topStackIndexes = trend.map((day) =>
    summary?.models.findLastIndex((_, index) => Number(day[`model${String(index)}`]) > 0) ?? -1);
  const rankedModels = rankModels(summary?.models ?? [], modelMetric);
  const maxModelMetric = rankedModels[0]?.[modelMetric] ?? 0;
  const selectedPerson = ranked.find((person) => person.user_id === selected);
  const label = (id: string, person?: UsagePersonSources) => {
    if (person?.evidence.some(providerOnly)) return t("pseudonym", { id });
    if (id.startsWith("gh:")) return `${t("notRecorded")} · ${id}`;
    return (canReadNames ? names[id] : undefined) ?? (id === userId ? t("you") : t("noIdentity"));
  };
  const activeIds = new Set(people.map((person) => person.user_id));
  const inspectionOnly = new Map((shown?.sources.inspection?.rows ?? [])
    .filter((row) => row.user_id !== userId && !activeIds.has(row.user_id))
    .map((row) => [row.user_id, row]));
  const selectedInspection = inspectionOnly.get(selected);
  function inspectionOwner(row: InspectionCounts) {
    return providerOnly(row) ? t("pseudonym", { id: row.user_id }) : `${label(row.user_id)} · ${row.user_id}`;
  }
  const category = (person: UsagePersonSources) => {
    if (person.user_id === null) return t("noOwner");
    if (person.evidence.some(providerOnly)) return t("pseudonyms");
    if ((canReadNames && identities[person.user_id] === "service") ||
        person.evidence.some((row) => row.identity_source === "neurwerk-api-key" && row.identity_assurance === "authenticated" && row.credential_kind === "managed")) return t("services");
    if (canReadNames && identities[person.user_id] === "human") return t("people");
    return t("unresolved");
  };
  const maxPersonMetric = ranked[0]?.total[metric] ?? 0;
  const origins = [...(shown?.sources.origins ?? [])].sort((a, b) => (b[originMetric] ?? 0) - (a[originMetric] ?? 0));
  const maxOriginMetric = origins[0]?.[originMetric] ?? 0;
  const llm = kind === "llm";
  const moneyTrend = trendMetric === "cost_usd" || trendMetric === "usage_cost_usd";
  const catalogueLabel = llm ? t("apiEquivalent") : t("cost");
  const metricOptions = <>
    {llm && <option value="total_tokens">{t("reportedTokens")}</option>}
    <option value="cost_usd">{catalogueLabel}</option>
    {llm && <option value="usage_cost_usd">{t("cost")}</option>}
    <option value="requests">{callsLabel}</option>
  </>;
  const moneyHeaders = <>
    <th className="px-3 text-right">{catalogueLabel}</th>
    {llm && <th className="px-3 text-right">{t("cost")}</th>}
  </>;
  function moneyCells(row: UsagePeriod) {
    return <>
      <td className="px-3 text-right tabular-nums"><AccountingValue metric={row.accounting?.cost_usd} reported={row.cost_usd} currency /></td>
      {llm && <td className="px-3 text-right tabular-nums"><AccountingValue metric={row.accounting?.usage_cost_usd} reported={row.usage_cost_usd ?? 0} currency /></td>}
    </>;
  }

  function credentialLabel(kind: string) {
    return kind === "managed" || kind === "personal" ? billing(kind) : kind;
  }

  function identityLabel(row: RecordedIdentity) {
    if (providerOnly(row)) return billing("providerOnly");
    if (row.identity_source === "github-account" && row.identity_assurance === "provider-attributed" && row.identity_mode === "linked") return billing("linked");
    if (row.identity_assurance !== "authenticated") return t("notRecorded");
    if (row.identity_source === "keycloak-jwt") return "Keycloak JWT";
    if (row.identity_source === "neurwerk-api-key" && row.credential_kind === "managed") return t("managedService");
    if (row.identity_source === "neurwerk-api-key" && row.credential_kind === "personal") return billing("personal");
    return t("notRecorded");
  }

  function inspectionTable({ rows, coverage }: InspectionReport) {
    const onlyWebSocket = rows.every((row) => row.transport === "websocket");
    const headers = {
      blocked: t("inspectionBlocked"), validated: t("inspectionValidated"),
      failed: t("inspectionFailed"), incomplete: t("inspectionIncomplete"), interrupted: t("inspectionInterrupted"),
    };
    return <>
      <p className="mt-2 text-sm text-muted-foreground">{t("inspectionHelp")}</p>
      <p className="mt-2 text-sm" role="status">
        {coverage.complete ? t("inspectionComplete") : t("inspectionPartial")}
        {coverage.provisional && ` · ${t("inspectionProvisional")}`}
        {coverage.stale && t("stale")}
      </p>
      {!rows.length ? <p className="mt-3 text-sm text-muted-foreground">{t("inspectionEmpty")}</p> :
        <div className="mt-3 max-h-96 overflow-auto"><table className="table w-full text-left text-sm">
          <thead className="sticky top-0 bg-card"><tr>
            {selected === "all" && <th>{t("person")}</th>}
            <th>{billing("identitySource")}</th><th>{billing("assurance")}</th><th>{t("transport")}</th>
            {inspectionOutcomes.map((key) => <th key={key} className="text-right">{headers[key]}</th>)}
          </tr></thead>
          <tbody>{rows.map((row) => <tr key={JSON.stringify([row.user_id, row.identity_source, row.identity_mode, row.credential_kind, row.transport])}>
            {selected === "all" && <td className="max-w-xs break-all">{inspectionOwner(row)}</td>}
            <td>{identityLabel(row)}</td>
            <td>{row.identity_assurance === "authenticated" ? billing("authenticated") : billing("attributed")}</td>
            <td>{row.transport === "websocket" ? "WebSocket" : row.transport.toUpperCase()}</td>
            {inspectionOutcomes.map((key) => <td key={key} className="text-right tabular-nums">
              {row.transport === "websocket" && key !== "blocked" ? "—" : count(row[key])}
            </td>)}
          </tr>)}</tbody>
          {rows.length > 1 && <tfoot className="sticky bottom-0 bg-card"><tr>
            <th colSpan={selected === "all" ? 4 : 3}>{t("inspectionTotal")}</th>
            {inspectionOutcomes.map((key) => <td key={key} className="text-right tabular-nums">
              {onlyWebSocket && key !== "blocked" ? "—" : count(rows.reduce((sum, row) => sum + row[key], 0))}
            </td>)}
          </tr></tfoot>}
        </table></div>}
    </>;
  }

  function evidenceTable(rows: UsageByEvidence[]) {
    const hasDispatch = rows.some((row) => row.transport === "websocket");
    return <div className="overflow-x-auto"><table className="table w-full text-left text-sm">
      <thead><tr>
        <th>{billing("identitySource")}</th><th>{billing("assurance")}</th><th>{t("transport")}</th>
        {hasDispatch && <th>{t("dispatch")}</th>}
        <th className="text-right">{t("tokens")}</th>{moneyHeaders}<th className="text-right">{callsLabel}</th>
      </tr></thead>
      <tbody>{rows.map((row) => <tr key={JSON.stringify([row.identity_source, row.identity_assurance, row.identity_mode, row.credential_kind, row.transport, row.provider_outcome, row.validation, row.delivery, row.usage_evidence])}>
        <td>{identityLabel(row)}
          {!row.identity_source && row.credential_kind && <small className="block text-muted-foreground">
            {billing("platform")}: {credentialLabel(row.credential_kind)}
          </small>}
        </td>
        <td>{row.identity_assurance === "authenticated" ? billing("authenticated")
          : row.identity_assurance === "provider-attributed" ? billing("attributed") : t("notRecorded")}</td>
        <td>{row.transport === "websocket" ? "WebSocket" : row.transport?.toUpperCase() ?? t("notRecorded")}</td>
        {hasDispatch && <td className="text-xs">{row.transport === "websocket" ? <>
          <div>{t("providerOutcome")}: {t(row.provider_outcome ?? "unknown")}</div>
          <div>{t("validation")}: {t(row.validation ?? "unknown")}</div>
          <div>{t("delivery")}: {t(row.delivery === "partial" ? "partialDelivery" : row.delivery ?? "unknown")}</div>
          <div>{t("usageEvidence")}: {t(row.usage_evidence ?? "unknown")}</div>
        </> : "—"}</td>}
        <td className="text-right tabular-nums"><AccountingValue metric={row.accounting?.tokens} reported={row.total_tokens} /></td>
        {moneyCells(row)}
        <td className="text-right tabular-nums">{count(row.requests)}</td>
      </tr>)}</tbody>
    </table></div>;
  }

  return (
    <main className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{kind === "llm" ? t("llmDescription") : t("mcpDescription")}{shown?.usage.coverage?.complete === false && t("partial")}{shown?.usage.coverage?.stale && t("stale")}</p>
        </div>
        <div className="flex items-center gap-3">
        <label className="flex items-center gap-2 text-sm">LLM
          <input type="checkbox" className="toggle toggle-primary toggle-sm" aria-label={t("showMcp")}
            checked={kind === "mcp"} onChange={(event) => {
              setKind(event.target.checked ? "mcp" : "llm");
              if (event.target.checked) {
                setFilters((current) => ({ ...current, transport: "" }));
                if (metric !== "requests") setMetric("cost_usd");
                if (modelMetric !== "requests") setModelMetric("cost_usd");
                if (originMetric !== "requests") setOriginMetric("cost_usd");
                if (trendMetric !== "requests") setTrendMetric("cost_usd");
              }
            }} />
          MCP
        </label>
        <button type="button" onClick={() => { setRefresh((value) => value + 1); }}
          className="btn btn-outline inline-flex items-center gap-2">
          <RefreshCw className="h-4 w-4" aria-hidden="true" /> {t("refresh")}
        </button>
        </div>
      </div>

      <section className={panel} aria-label={t("filters")}>
        {isAdmin && (
          <label className="mb-4 flex max-w-md flex-col gap-1 text-xs font-medium text-muted-foreground">
            {t("person")}
            <select className={control} value={selected} onChange={(event) => { setSelected(event.target.value); }}>
              <option value="all">{t("all")}</option>
              <option value={userId}>{t("mine")}</option>
              {selected !== "all" && selected !== userId && !activeIds.has(selected) && !inspectionOnly.has(selected) && (
                <option value={selected}>{label(selected, selectedPerson)}</option>
              )}
              {[t("people"), t("services"), t("pseudonyms"), t("unresolved")].map((group) => <optgroup key={group} label={group}>
                {(selected === "all" ? ranked : directory).filter((person) => person.user_id !== null && person.user_id !== userId && activeIds.has(person.user_id) && category(person) === group).map((person) => person.user_id !== null && <option key={person.user_id} value={person.user_id}>{label(person.user_id, person)}{!person.user_id.startsWith("gh:") && ` · ${person.user_id}`}</option>)}
              </optgroup>)}
              {inspectionOnly.size > 0 && <optgroup label={t("inspectionOnly")}>
                {[...inspectionOnly.values()].map((row) => <option key={row.user_id} value={row.user_id}>{inspectionOwner(row)}</option>)}
              </optgroup>}
            </select>
          </label>
        )}
        <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
          event.preventDefault();
          const chosen = { start: draftStart, end: draftEnd };
          if (!today || !validRange(chosen, today)) {
            setDateError(t("dateError"));
            return;
          }
          setDateError(null);
          setRange(chosen);
          setPreset("custom");
        }}>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">{t("from")}
            <input aria-label={t("from")} type="date" className="input input-bordered bg-base-100" value={draftStart}
              max={today} onChange={(event) => { setDraftStart(event.target.value); setPreset("custom"); }} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">{t("to")}
            <input aria-label={t("to")} type="date" className="input input-bordered bg-base-100" value={draftEnd}
              max={today} onChange={(event) => { setDraftEnd(event.target.value); setPreset("custom"); }} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">{t("range")}
            <select className={control} value={preset} onChange={(event) => {
              const next = event.target.value as UsagePreset;
              setPreset(next);
              if (next !== "custom" && today) {
                const chosen = presetRange(today, next);
                setDraftStart(chosen.start);
                setDraftEnd(chosen.end);
                setRange(chosen);
                setDateError(null);
              }
            }}>
              <option value="month">{t("month")}</option>
              <option value="7d">{t("week")}</option>
              <option value="30d">{t("thirty")}</option>
              <option value="last_month">{t("prevMonth")}</option>
              <option value="custom">{t("custom")}</option>
            </select>
          </label>
          <button type="submit" className="btn btn-primary">{t("apply")}</button>
          <span className="pb-2 text-xs text-muted-foreground">
            {shown ? shown.usage.timezone : t("maxRange")}
          </span>
          {dateError && <p role="alert" className="w-full text-sm text-destructive">{dateError}</p>}
        </form>
        <details className="mt-4">
          <summary className="cursor-pointer text-sm">{t("moreFilters")}</summary>
          {llm && <label className="mt-3 flex max-w-xs flex-col gap-1 text-xs text-muted-foreground">
            {t("transport")}
            <select className={control} value={filters.transport ?? ""}
              onChange={(event) => {
                const transport = event.target.value;
                setFilters({ ...filters, transport, ...(transport === "websocket" && { request_id: "" }) });
              }}>
              <option value="">{billing("all")}</option>
              <option value="http">HTTP</option>
              <option value="sse">SSE</option>
              <option value="websocket">WebSocket</option>
              <option value="unknown">{t("stateUnknown")}</option>
            </select>
          </label>}
          <div className="mt-3"><GatewayClassificationFilters value={filters} onChange={setFilters} /></div>
        </details>
        {Object.values(filters).some(Boolean) && <button type="button" className="btn btn-outline mt-3" onClick={() => { setFilters({}); }}>{t("clear")}</button>}
      </section>

      {!shown && (
        <div className={panel} role={error ? "alert" : "status"}>
          {error ? t(error) : t("loading")}
        </div>
      )}
      {shown && summary && (
        <>
          {loading && <p role="status" className="text-sm text-muted-foreground">{t("refreshing")}</p>}
          {error && <p role="alert" className="text-sm text-destructive">{t("retained")}</p>}
          <section aria-label={t("totals")} className={`grid gap-3 sm:grid-cols-2 ${llm ? "xl:grid-cols-6" : "xl:grid-cols-5"}`}>
            {([
              [t("tokens"), <AccountingValue key="tokens" metric={summary.totals.accounting.tokens} reported={summary.totals.total_tokens} />],
              [catalogueLabel, <AccountingValue key="catalogue" metric={summary.totals.accounting.cost_usd} reported={summary.totals.cost_usd} currency />],
              ...(llm ? [[t("cost"), <AccountingValue key="cost" metric={summary.totals.accounting.usage_cost_usd} reported={summary.totals.usage_cost_usd} currency />] as const] : []),
              [callsLabel, count(summary.totals.requests)],
              [kind === "mcp" ? t("servers") : t("models"), count(summary.models.length)],
              [selected === "all" ? t("principals") : t("completeness"),
                selected === "all" ? count(ranked.filter((person) => person.user_id !== null).length) : t(({ known: "stateKnown", partial: "statePartial", unknown: "stateUnknown" } as const)[summary.totals.accounting.tokens.state])],
            ] as const).map(([title, value]) => (
              <div key={title} className={panel}>
                <h2 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</h2>
                <p className="mt-3 text-2xl font-semibold tabular-nums sm:text-3xl">{value}</p>
              </div>
            ))}
          </section>
          {llm && shown.sources.evidence.length > 0 && <section className={panel} aria-label={t("evidence")}>
            <h2 className="mb-3 text-xl font-semibold">{t("evidence")}</h2>
            {evidenceTable(shown.sources.evidence)}
          </section>}
          {llm && <section className={panel} aria-label={t("inspections")}>
            <h2 className="text-xl font-semibold">{t("inspections")}</h2>
            {shown.sources.inspection ? inspectionTable(shown.sources.inspection)
              : <p className="mt-2 text-sm text-muted-foreground">{t("inspectionRequestId")}</p>}
          </section>}
          <section className={panel} aria-label={t("perPerson")}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="break-all text-xl font-semibold">{selected === "all" ? t("perPerson") : t("usageFor", { name: selectedInspection ? inspectionOwner(selectedInspection) : label(selected, selectedPerson) })}</h2>
              <label className="text-xs text-muted-foreground">{t("rankBy")} {" "}<select className={control} value={metric} onChange={(event) => { setMetric(event.target.value as PersonMetric); }}>
                {metricOptions}
              </select></label>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">{t("selectPerson")}</p>
            {shown.sources.key_name_enrichment && (shown.sources.key_name_enrichment.limit_reached || shown.sources.key_name_enrichment.lookup_failed) && <p role="status" className="mt-2 text-sm text-muted-foreground">
              {shown.sources.key_name_enrichment.limit_reached && t("limited")}
              {shown.sources.key_name_enrichment.lookup_failed && t("failedLookup")}
              {t("lookups", { found: shown.sources.key_name_enrichment.looked_up_keys, total: shown.sources.key_name_enrichment.eligible_keys })}
            </p>}
            <div className="mt-5 overflow-x-auto"><table className="table w-full min-w-[640px] text-left text-sm">
              <thead className="border-b border-border text-xs uppercase text-muted-foreground"><tr>
                <th className="py-3 pr-4">{t("person")}</th><th className="px-3 text-right">{t("tokens")}</th>
                {moneyHeaders}<th className="pl-3 text-right">{callsLabel}</th>
              </tr></thead><tbody>{visiblePeople.map((person) => {
                const id = person.user_id ?? "unknown";
                const expanded = expandedPerson === id;
                return <Fragment key={id}><tr className="border-b border-border/70">
                  <td className="max-w-xs py-3 pr-4 font-medium"><button type="button" aria-expanded={expanded}
                    className="w-full text-left hover:text-primary focus-visible:outline-2 focus-visible:outline-primary"
                    onClick={() => { setExpandedPerson(expanded ? null : id); }}>
                    <span className="break-all">{person.user_id === null ? t("noOwner") : label(person.user_id, person)}</span>
                    <span className="ml-2 text-xs text-muted-foreground" aria-hidden="true">{expanded ? "▴" : "▾"}</span>
                    {llm && <span className="mt-1 block text-xs text-muted-foreground">{[...new Set(person.evidence.map(identityLabel))].join(" · ")}</span>}
                    <span className="mt-2 block h-1.5 rounded-full bg-muted"><span className="block h-full rounded-full bg-primary"
                      style={{ width: usageBarWidth(person.total[metric] ?? 0, maxPersonMetric) }} /></span>
                  </button></td>
                  <td className="px-3 text-right tabular-nums"><AccountingValue metric={person.total.accounting?.tokens} reported={person.total.total_tokens} /></td>
                  {moneyCells(person.total)}
                  <td className="pl-3 text-right tabular-nums">{count(person.total.requests)}</td>
                </tr>{expanded && <tr className="border-b border-border/70 bg-muted/30"><td colSpan={llm ? 5 : 4} className="p-4">
                   {llm && selected === "all" && <div className="mb-5">
                     <p className="mb-2 text-sm font-medium">{t("evidence")}</p>
                     {evidenceTable(person.evidence)}
                   </div>}
                   <p className="mb-2 text-sm font-medium">{t("origins")}</p>
                   {person.apps.length ? <table className="table w-full text-left text-sm"><thead><tr>
                      <th>App</th><th className="text-right">{t("tokens")}</th>{moneyHeaders}<th className="text-right">{callsLabel}</th>
                   </tr></thead><tbody>{person.apps.map((app) => <tr key={app.id ?? "unknown"}>
                     <td className="break-all">{app.id ? appLabels.get(app.id) ?? app.id : t("noApp")}</td>
                     <td className="text-right tabular-nums"><AccountingValue metric={app.accounting?.tokens} reported={app.total_tokens} /></td>
                     {moneyCells(app)}
                     <td className="text-right tabular-nums">{count(app.requests)}</td>
                   </tr>)}</tbody></table> : <p className="text-sm text-muted-foreground">{t("noAppUsage")}</p>}
                   <p className="mb-2 mt-5 text-sm font-medium">{t("keys")}</p>
                   <p className="mb-2 text-xs text-muted-foreground">{t("noKeyHelp")}</p>
                  {person.credentials.length ? <table className="table w-full text-left text-sm"><thead><tr>
                    <th>{t("key")}</th><th className="text-right">{t("tokens")}</th>{moneyHeaders}<th className="text-right">{callsLabel}</th>
                  </tr></thead><tbody>{person.credentials.map((key) => <tr key={JSON.stringify([key.id, key.kind])}>
                    <td className="break-all">{key.id ? sourceLabel(key) : t("noKey")}{key.id && key.name && <span className="ml-2 text-xs text-muted-foreground">{key.id}</span>}
                      {key.kind && <small className="block text-muted-foreground">{credentialLabel(key.kind)}</small>}
                    </td>
                    <td className="text-right tabular-nums"><AccountingValue metric={key.accounting?.tokens} reported={key.total_tokens} /></td>
                    {moneyCells(key)}
                    <td className="text-right tabular-nums">{count(key.requests)}</td>
                  </tr>)}</tbody></table> : <p className="text-sm text-muted-foreground">{t("noKeyUsage")}</p>}
                </td></tr>}</Fragment>;
              })}{ranked.length === 0 && <tr><td colSpan={llm ? 5 : 4} className="py-8 text-center text-muted-foreground">{t("empty")}</td></tr>}</tbody>
            </table></div>
            {visiblePeople.length < ranked.length && <button type="button" className="btn btn-outline mt-4" onClick={() => { setPersonLimit((limit) => limit + 20); }}>{t("more", { visible: visiblePeople.length, total: ranked.length })}</button>}
          </section>
          <section className={panel} aria-label={t("perApp")}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl font-semibold">{t("perApp")}</h2>
              <label className="text-xs text-muted-foreground">{t("rankBy")} {" "}<select className={control} value={originMetric} onChange={(event) => { setOriginMetric(event.target.value as PersonMetric); }}>
                {metricOptions}
              </select></label>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">{t("appHelp")}</p>
            <div className="mt-5 overflow-x-auto"><table className="table w-full min-w-[640px] text-left text-sm">
              <thead className="border-b border-border text-xs uppercase text-muted-foreground"><tr>
                <th className="py-3 pr-4">{t("appOrKey")}</th><th className="px-3 text-right">{t("tokens")}</th>{moneyHeaders}<th className="pl-3 text-right">{callsLabel}</th>
              </tr></thead><tbody>{origins.map((origin) => <tr key={JSON.stringify([origin.id, origin.kind])} className="border-b border-border/70 last:border-0">
                <td className="max-w-xs py-3 pr-4 font-medium"><span className="break-all">{origin.kind === "app" ? sourceLabel(origin) : origin.id ? origin.name ?? t("keyUnknown") : t("noSource")}</span>
                  {origin.kind !== "app" && origin.id && <span className="ml-2 break-all text-xs font-normal text-muted-foreground">(ID: {origin.id})</span>}
                  <div className="mt-2 h-1.5 rounded-full bg-muted"><div className="h-full rounded-full bg-primary" style={{ width: usageBarWidth(origin[originMetric] ?? 0, maxOriginMetric) }} /></div>
                </td>
                <td className="px-3 text-right tabular-nums"><AccountingValue metric={origin.accounting?.tokens} reported={origin.total_tokens} /></td>
                {moneyCells(origin)}
                <td className="pl-3 text-right tabular-nums">{count(origin.requests)}</td>
              </tr>)}{origins.length === 0 && <tr><td colSpan={llm ? 5 : 4} className="py-8 text-center text-muted-foreground">{t("empty")}</td></tr>}</tbody>
            </table></div>
          </section>
          <section className={panel} aria-label={kind === "mcp" ? t("byServer") : t("byModel")}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl font-semibold">{kind === "mcp" ? t("perServer") : t("perModel")}</h2>
              <label className="text-xs text-muted-foreground">{t("rankBy")} {" "}
                <select className={control} value={modelMetric}
                  onChange={(event) => { setModelMetric(event.target.value as PersonMetric); }}>
                  {metricOptions}
                </select>
              </label>
            </div>
            <div className="mt-5 overflow-x-auto">
              <table className="table w-full min-w-[640px] text-left text-sm">
                <thead className="border-b border-border text-xs uppercase text-muted-foreground">
                  <tr><th className="py-3 pr-4">{kind === "mcp" ? t("server") : t("model")}</th>
                    {llm && <th className="px-3">{billing("billing")}</th>}
                    <th className="px-3 text-right">{t("tokens")}</th>
                    {moneyHeaders}<th className="pl-3 text-right">{callsLabel}</th></tr>
                </thead>
                <tbody>
                  {rankedModels.map((model) => (
                    <tr key={model.model ?? "unknown"} className="border-b border-border/70 last:border-0">
                      <td className="max-w-xs py-3 pr-4 font-medium">
                        <span className="break-all">{model.model ?? t("unknownModel")}</span>
                        <div className="mt-2 h-1.5 rounded-full bg-muted">
                          <div className="h-full rounded-full bg-primary"
                            style={{ width: usageBarWidth(model[modelMetric] ?? 0, maxModelMetric) }} />
                        </div>
                      </td>
                      {llm && <td className="px-3">{billing(model.billing_classification ?? "unknown")}</td>}
                      <td className="px-3 text-right tabular-nums"><AccountingValue metric={model.accounting?.tokens} reported={model.total_tokens} /></td>
                      {moneyCells(model)}
                      <td className="pl-3 text-right tabular-nums">{count(model.requests)}</td>
                    </tr>
                  ))}
                  {summary.models.length === 0 && (
                    <tr><td colSpan={llm ? 6 : 4} className="py-8 text-center text-muted-foreground">{t("empty")}</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          <section className={panel} aria-label={t("trend")}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl font-semibold">{t("reportedTrend")}</h2>
              <label className="text-xs text-muted-foreground">{t("show")} {" "}
                <select className={control} value={trendMetric}
                  onChange={(event) => { setTrendMetric(event.target.value as PersonMetric); }}>
                  {metricOptions}
                </select>
              </label>
            </div>
            <p className="mt-2 text-xs text-muted-foreground">{t("bars")}</p>
            {summary.models.length === 0 ? (
              <p className="py-12 text-center text-sm text-muted-foreground">{t("empty")}</p>
            ) : (
              <div className="mt-4 h-64 w-full min-w-0 sm:h-72"
                aria-label={t(kind === "mcp" ? "chartTools" : "chartModels", { metric: trendMetric === "cost_usd" ? catalogueLabel : moneyTrend ? t("cost") : trendMetric === "requests" ? callsLabel : t("tokens") })}>
                <ResponsiveContainer width="100%" height="100%" minWidth={0}>
                  <BarChart data={trend} accessibilityLayer margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                     <CartesianGrid vertical={false} stroke="var(--border-color)" />
                    <XAxis dataKey="date" tickFormatter={dayLabel} minTickGap={32}
                      tick={{ fontSize: 11, fill: "var(--muted-foreground)" }} axisLine={false} tickLine={false} />
                    <YAxis width={65} allowDecimals={moneyTrend}
                      tickFormatter={(value: number) => new Intl.NumberFormat(locale, {
                        notation: "compact", maximumFractionDigits: moneyTrend ? 4 : trendMetric === "requests" ? 0 : 1,
                        ...(moneyTrend ? { style: "currency", currency: "USD" } : {}),
                      }).format(value)} tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
                      axisLine={false} tickLine={false} />
                    <Tooltip
                      cursor={{ fill: "var(--muted)", opacity: 0.3 }}
                       contentStyle={{ background: "var(--card)", color: "var(--foreground)", borderColor: "var(--border-color)", borderRadius: 8 }}
                      labelFormatter={(value) => typeof value === "string" ? value : typeof value === "number" ? String(value) : ""}
                      formatter={(value, name) => [moneyTrend ? dollars(Number(value)) : count(Number(value)), String(name)]}
                    />
                    {summary.models.map((model, index) => (
                      <Bar key={JSON.stringify(model.model)} name={model.model ?? t("unknownModel")}
                        dataKey={`model${String(index)}`} stackId="usage" fill={colors.get(model.model)}
                        stroke="var(--card)" strokeWidth={1}
                        maxBarSize={36} isAnimationActive={false}
                        shape={(props) => (
                          <Rectangle {...props} radius={topStackIndexes[props.index] === index ? [4, 4, 0, 0] : 0} />
                        )} />
                    ))}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </section>
          <section className={panel} aria-label={t("daily")}>
            <h2 className="text-xl font-semibold">{t("daily")}</h2>
            <div className="mt-4 max-h-[32rem] overflow-auto">
               <table className="table w-full min-w-[560px] text-left text-sm">
                 <thead className="sticky top-0 border-b border-border bg-card text-xs uppercase text-muted-foreground">
                  <tr><th className="py-3">{t("date")}</th><th className="px-3 text-right">{t("tokens")}</th>
                    {moneyHeaders}<th className="pl-3 text-right">{callsLabel}</th></tr>
                </thead>
                <tbody>{[...summary.daily].reverse().map((day) => (
                  <tr key={day.date} className="border-b border-border/70 last:border-0">
                    <td className="py-3">{dayLabel(day.date)}</td>
                    <td className="px-3 text-right tabular-nums"><AccountingValue metric={day.accounting.tokens} reported={day.total_tokens} /></td>
                    {moneyCells(day)}
                    <td className="pl-3 text-right tabular-nums">{count(day.requests)}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </main>
  );
}
