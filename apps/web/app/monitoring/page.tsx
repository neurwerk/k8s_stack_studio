"use client";

import { ChevronDown, RefreshCw } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { Fragment, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { AccountingValue } from "@/components/accounting-value";
import { ApiRequestError } from "@/lib/api/client";
import { fetchMonitoring } from "@/lib/api/monitoring";
import type { MonitoringWindow, Overview, Sample, ServerReadings } from "@/lib/api/monitoring";
import { fetchAllDailyUsage } from "@/lib/api/usage";
import type { UsageMetric } from "@/lib/api/usage";
import { useVerifiedSession } from "@/lib/auth/session-context";
import { usageSummary } from "@/lib/usage-dashboard";

const panel = "card min-w-0 border border-border bg-card p-4 sm:p-6";
const heading = "text-xs font-semibold uppercase tracking-wide text-muted-foreground";
const cell = "px-3 text-right tabular-nums";
const tick = { fontSize: 11, fill: "var(--muted-foreground)" };
const tooltip = { background: "var(--card)", color: "var(--foreground)", borderColor: "var(--border-color)", borderRadius: 8 };
const windows = ["1h", "24h", "7d"] as const;
const missing = "—";

export default function MonitoringPage() {
  const session = useVerifiedSession();
  const auth = useTranslations("auth");
  if (!session.monitoring_available) return <p className="p-6 text-sm text-muted-foreground">{auth("denied")}</p>;
  return <Dashboard key={session.subject} usageAvailable={session.monitoring_usage_available === true} />;
}

function Dashboard({ usageAvailable }: { usageAvailable: boolean }) {
  const t = useTranslations("monitoring");
  const usage = useTranslations("usage");
  const locale = useLocale();
  const [range, setRange] = useState<MonitoringWindow>("24h");
  const [refresh, setRefresh] = useState(0);
  const [result, setResult] = useState<{ range: MonitoringWindow; data: Overview }>();
  const [error, setError] = useState<MonitoringWindow>();
  const data = result?.range === range ? result.data : undefined;
  const last = data?.samples.at(-1);
  const meters = data?.servers.filter((server) => server.power) ?? [];
  const average = meters[0]?.power_average_seconds;
  const powerLabel = average && meters.every((s) => s.power_average_seconds === average)
    ? `${t("power")} · ${duration(average)}` : t("power");

  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    async function load() {
      if (document.hidden || loading) return;
      loading = true;
      try {
        const data = await fetchMonitoring(range, controller.signal);
        if (controller.signal.aborted) return;
        setResult({ range, data });
        setError(undefined);
      } catch (e) {
        if (controller.signal.aborted) return;
        if (e instanceof ApiRequestError && e.status < 500) setResult(undefined);
        setError(range);
      } finally {
        loading = false;
      }
    }
    void load();
    const interval = window.setInterval(() => { void load(); }, 30_000);
    const onVisibilityChange = () => { void load(); };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      controller.abort();
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [range, refresh]);

  return (
    <main className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
        <div className="flex flex-wrap items-center gap-3">
          {data?.partial && <span role="status" className="text-xs text-muted-foreground">{usage("statePartial")}</span>}
          {last && <span className="text-xs tabular-nums text-muted-foreground">
            {new Date(last.time * 1000).toLocaleTimeString(locale)}
          </span>}
          <select aria-label={usage("range")} className="select select-bordered w-auto min-w-0 bg-base-100 text-sm"
            value={range} onChange={(event) => { setRange(event.target.value as MonitoringWindow); }}>
            {windows.map((w) => <option key={w} value={w}>{w}</option>)}
          </select>
          <button type="button" onClick={() => { setRefresh((n) => n + 1); }}
            className="btn btn-outline inline-flex items-center gap-2">
            <RefreshCw className="h-4 w-4" aria-hidden="true" /> {usage("refresh")}
          </button>
        </div>
      </div>
      {!data || !last ? (
        <div className={panel} role={error === range ? "alert" : "status"}>
          {t(error === range ? "loadFailed" : "loading")}
        </div>
      ) : (
        <>
          {error === range && <p role="alert" className="text-sm text-destructive">{usage("retained")}</p>}
          <Totals data={data} last={last} range={range} usageAvailable={usageAvailable} refresh={refresh}
            meters={meters} powerLabel={powerLabel} />
          <div className={meters.length ? "grid gap-5 lg:grid-cols-2" : undefined}>
            <Trend title={t("traffic")} range={range} samples={data.samples} partial={!data.traffic_complete} lines={[
              ["requests", t("requests"), 1], ["rejected", t("rejected"), 5], ["errors", t("errors"), 4],
            ]} />
            {meters.length > 0 && <Trend title={powerLabel} range={range} samples={data.samples}
              lines={[["watts", t("chassis"), 3]]} watts />}
          </div>
          {data.servers.some((s) => s.gpu) && <GPUUsage servers={data.servers} range={range} />}
          <div className="grid gap-5 lg:grid-cols-2">
            <Trend title={t("load")} range={range} samples={data.samples} lines={[
              ["streams", t("streams"), 1], ["analyses", t("analyses"), 3], ["queued", t("queued"), 4],
            ]} />
            <Trend title="Kubernetes" range={range} samples={data.samples} percent lines={[
              ["cpu", "CPU", 1], ["memory", "RAM", 3],
            ]} />
          </div>
          {data.servers.length > 0 && <Infrastructure servers={data.servers} />}
        </>
      )}
    </main>
  );
}

function Cost({ today, bucket, refresh }: { today: string; bucket: number; refresh: number }) {
  const t = useTranslations("monitoring");
  const [cost, setCost] = useState<{ metric: UsageMetric; stale: boolean; provisional: boolean } | null>();
  useEffect(() => {
    const controller = new AbortController();
    const bounds = { start: today, end: today };
    async function load() {
      const results = await Promise.allSettled((["llm", "mcp"] as const).map((kind) =>
        fetchAllDailyUsage(bounds, controller.signal, {}, kind)));
      if (controller.signal.aborted) return;
      const reports = results.flatMap((r) => r.status === "fulfilled" ? [r.value] : []);
      const first = reports[0];
      if (!first?.coverage) {
        setCost(null);
        return;
      }
      const complete = reports.length === results.length && reports.every((r) => r.coverage?.complete);
      const summary = usageSummary({
        ...first, days: reports.flatMap((r) => r.days), coverage: { ...first.coverage, complete },
      });
      setCost({
        metric: summary.totals.accounting.usage_cost_usd,
        stale: reports.some((r) => r.coverage?.stale),
        provisional: reports.some((r) => r.coverage?.provisional),
      });
    }
    void load();
    return () => { controller.abort(); };
  }, [today, bucket, refresh]);
  if (!cost) return cost === null ? missing : "…";
  return <>
    <AccountingValue metric={cost.metric} reported={cost.metric.reported_sum} currency />
    <small className="block text-xs font-normal text-muted-foreground">
      LLM + MCP{(cost.stale || cost.provisional) && ` · ${t(cost.stale ? "stale" : "provisional")}`}
    </small>
  </>;
}

function duration(seconds: number) {
  return seconds % 60 === 0 ? `${String(seconds / 60)} min` : `${String(seconds)} s`;
}

function Totals({ data, last, range, usageAvailable, refresh, meters, powerLabel }: {
  data: Overview; last: Sample; range: MonitoringWindow; usageAvailable: boolean; refresh: number;
  meters: ServerReadings[]; powerLabel: string;
}) {
  const t = useTranslations("monitoring");
  const usage = useTranslations("usage");
  const locale = useLocale();
  const { totals, servers, electricity } = data;
  const partial = usage("statePartial");
  const gaps = !data.traffic_complete || data.samples.some((s) => s.requests === null);
  const status = (count: number | null) => {
    if (count === null) return missing;
    const n = Math.round(count).toLocaleString(locale);
    if (!totals.requests) return n;
    const ratio = (count / totals.requests).toLocaleString(locale, { style: "percent", maximumFractionDigits: 2 });
    return <>{ratio}<small className="block text-xs font-normal text-muted-foreground">
      {n} / {Math.round(totals.requests).toLocaleString(locale)}
    </small></>;
  };
  const cards: [string, ReactNode, string?][] = [
    [t("rate"), data.current.requests?.toLocaleString(locale, { maximumSignificantDigits: 4 }) ?? missing],
    [`${t("rejected")} · ${range}`, status(totals.rejected), gaps && totals.rejected !== null ? partial : undefined],
    [`${t("errors")} · ${range}`, status(totals.errors), gaps && totals.errors !== null ? partial : undefined],
  ];
  if (meters.length) {
    const watts = meters.flatMap((s) => s.watts ?? []);
    const kwh = meters.flatMap((s) => s.kwh ?? []);
    const hosts = servers.filter((s) => s.kind === "physical").length;
    cards.push([powerLabel, watts.length ? `${Math.round(watts.reduce((a, b) => a + b)).toLocaleString(locale)} W` : missing,
      watts.length && watts.length < hosts ? partial : undefined]);
    if (electricity) {
      const price = kwh.reduce((a, b) => a + b, 0) * electricity.price_per_kwh;
      cards.push([t("electricity"), kwh.length ? price.toLocaleString(locale, {
        style: "currency", currency: electricity.currency, maximumFractionDigits: 4,
      }) : missing, kwh.length && kwh.length < hosts ? partial : undefined]);
    }
  }
  if (usageAvailable) cards.push([t("api"), <Cost key={data.today} today={data.today} bucket={Math.floor(last.time / 300)} refresh={refresh} />]);
  const columns = ["xl:grid-cols-3", "xl:grid-cols-4", "xl:grid-cols-5", "xl:grid-cols-6"];
  return <section aria-label={usage("totals")} className={`grid gap-3 sm:grid-cols-2 ${columns[cards.length - 3] ?? ""}`}>
    {cards.map(([title, value, detail]) => <div key={title} className={panel}>
      <h2 className={heading}>{title}</h2>
      <p className="mt-3 text-2xl font-semibold tabular-nums wrap-anywhere sm:text-3xl">{value}</p>
      {detail && <small className="text-xs text-muted-foreground">{detail}</small>}
    </div>)}
  </section>;
}

function Trend({ title, samples, lines, range, percent = false, watts = false, partial = false }: {
  title: string; samples: Sample[]; lines: [Exclude<keyof Sample, "time">, string, number][];
  range: MonitoringWindow; percent?: boolean; watts?: boolean; partial?: boolean;
}) {
  const locale = useLocale();
  const t = useTranslations("monitoring");
  const usage = useTranslations("usage");
  const last = samples.at(-1);
  const label = new Intl.DateTimeFormat(locale, range === "7d" ? { month: "short", day: "numeric" }
    : { hour: "2-digit", minute: "2-digit" });
  const stamp = new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const number = new Intl.NumberFormat(locale, percent ? { maximumFractionDigits: 1 } : { maximumSignificantDigits: 4 });
  const format = (v: number) => `${number.format(v)}${percent ? "%" : watts ? " W" : ""}`;
  const available = lines.filter(([key]) => samples.some((s) => s[key] !== null));
  return <section className={panel} aria-label={title}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-xl font-semibold">{title}</h2>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
        {lines.map(([key, name, color]) => <span key={key} className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full" style={{ background: `var(--chart-${String(color)})` }} />
          {name} <strong className="text-foreground">{last?.[key] == null ? missing : format(last[key])}</strong>
        </span>)}
        {available.length > 0 && (partial || lines.some(([key]) => samples.some((s) => s[key] === null))) &&
          <span>{usage("statePartial")}</span>}
      </div>
    </div>
    {!available.length ? <p className="py-12 text-center text-sm text-muted-foreground">{t("noData")}</p>
      : <div className="mt-4 h-48 w-full min-w-0">
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <LineChart data={samples} accessibilityLayer margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid vertical={false} stroke="var(--border-color)" />
            <XAxis dataKey="time" tickFormatter={(v: number) => label.format(v * 1000)} minTickGap={32}
              tick={tick} axisLine={false} tickLine={false} />
            <YAxis width={65} domain={percent ? [0, 100] : [0, "auto"]} tickFormatter={format}
              tick={tick} axisLine={false} tickLine={false} />
            <Tooltip contentStyle={tooltip} labelFormatter={(v) => stamp.format(Number(v) * 1000)}
              formatter={(value, name) => [format(Number(value)), String(name)]} />
            {available.map(([key, name, color]) => <Line key={key} dataKey={key} name={name}
              stroke={`var(--chart-${String(color)})`} strokeWidth={2} dot={false} isAnimationActive={false} />)}
          </LineChart>
        </ResponsiveContainer>
      </div>}
  </section>;
}

function percentage(value: number | null | undefined, locale: string) {
  return value == null ? missing : `${value.toLocaleString(locale, { maximumFractionDigits: 1 })}%`;
}

function GPUUsage({ servers, range }: { servers: ServerReadings[]; range: MonitoringWindow }) {
  const t = useTranslations("monitoring");
  const usage = useTranslations("usage");
  const locale = useLocale();
  const devices = servers.flatMap((s) => s.gpus.map((gpu) => ({ server: s, gpu })));
  return <section className={panel}>
    <h2 className="text-xl font-semibold">{t("gpu")}</h2>
    {!devices.length ? <p className="py-12 text-center text-sm text-muted-foreground">{t("noData")}</p> :
      <div className="mt-5 overflow-x-auto"><table className="table w-full min-w-[640px] text-left text-sm">
        <thead className="border-b border-border text-xs uppercase text-muted-foreground"><tr>
          <th className="py-3 pr-4">GPU</th><th>{range}</th><th className={cell}>{t("current")}</th>
          <th className={cell}>{t("average")}</th><th className={cell}>{t("high")}</th>
        </tr></thead>
        <tbody>{devices.map(({ server, gpu }) => <tr key={`${server.id}:${String(gpu.index)}`} className="border-b border-border/70">
          <td className="py-3 pr-4 font-medium">{server.name} · GPU {gpu.index}
            {gpu.model && <small className="block text-xs text-muted-foreground">{gpu.model}</small>}</td>
          <td className="w-1/3"><div className="h-10 min-w-28">
            <ResponsiveContainer width="100%" height="100%" minWidth={0}>
              <LineChart data={gpu.history.map((value) => ({ value }))}>
                <YAxis hide domain={[0, 100]} />
                <Line dataKey="value" stroke="var(--chart-1)" dot={false} strokeWidth={2} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div></td>
          <td className={cell}>{percentage(gpu.history.at(-1), locale)}</td>
          <td className={cell}>{percentage(gpu.average, locale)}</td>
          <td className={cell}>{percentage(gpu.high_percent, locale)}
            {gpu.partial && <small className="block text-xs text-muted-foreground">{usage("statePartial")}</small>}</td>
        </tr>)}</tbody>
      </table></div>}
  </section>;
}

function DiskSpace({ server }: { server: ServerReadings }) {
  const t = useTranslations("monitoring");
  const locale = useLocale();
  const disks = server.filesystems;
  if (!disks?.length) return missing;
  const root = disks.find((disk) => disk.mountpoint === "/");
  function space(bytes: number) {
    if (bytes === 0) return "0 B";
    const unit = bytes >= 2 ** 30 ? 3 : bytes >= 2 ** 20 ? 2 : bytes >= 1024 ? 1 : 0;
    const units = ["B", "KiB", "MiB", "GiB"] as const;
    return `${(bytes / 1024 ** unit).toLocaleString(locale, { maximumFractionDigits: 1 })} ${units[unit]}`;
  }
  return <details className="whitespace-nowrap">
    <summary className="cursor-pointer focus-visible:outline-2 focus-visible:outline-primary"
      aria-label={`${server.name} · ${t("diskAvailable")}`}>
      {root ? `/ · ${space(root.available_bytes)}` : t("volumes", { count: disks.length })}
    </summary>
    <ul className="mt-2 space-y-2 text-left text-xs">
      {disks.map((disk) => <li key={disk.mountpoint}>
        <div className="font-medium">{disk.mountpoint}</div>
        <div>{space(disk.available_bytes)} / {space(disk.usable_bytes)}</div>
        <div className="text-muted-foreground">{t("diskUsed", {
          value: percentage(100 * (1 - disk.available_bytes / disk.usable_bytes), locale),
        })}</div>
      </li>)}
    </ul>
  </details>;
}

function Infrastructure({ servers }: { servers: ServerReadings[] }) {
  const t = useTranslations("monitoring");
  const locale = useLocale();
  const [expanded, setExpanded] = useState<string[]>([]);
  const nodes = servers.some((s) => s.node);
  const power = servers.some((s) => s.power);
  function rate(value: number | null, network = false) {
    if (value == null) return missing;
    const scaled = value * (network ? 8 : 1) / 1e6;
    return scaled > 0 && scaled < 0.01 ? "<0.01" : scaled.toLocaleString(locale, { maximumFractionDigits: 2 });
  }
  function row(server: ServerReadings, children = 0) {
    const open = expanded.includes(server.id);
    return <tr key={server.id} className="border-b border-border/70">
      <td className={`py-3 pr-4 font-medium ${server.host ? "pl-8" : ""}`}>
        {children ? <button type="button" aria-expanded={open}
          className="w-full text-left hover:text-primary focus-visible:outline-2 focus-visible:outline-primary"
          onClick={() => { setExpanded(open ? expanded.filter((id) => id !== server.id) : [...expanded, server.id]); }}>
          {server.name} <span className="ml-2 inline-flex items-center gap-1 text-xs text-muted-foreground">
            {children} VM <ChevronDown aria-hidden="true" className={`h-3 w-3 ${open ? "rotate-180" : ""}`} />
          </span>
        </button> : server.name}
      </td>
      <td>{t(server.kind)}</td>
      {nodes && <>
        <td>{server.node && (server.online == null ? missing :
          <span className={server.online ? "text-success" : "text-error"}>
            {t(server.online ? "online" : "offline")}
          </span>)}</td>
        <td className={cell}>{server.node && percentage(server.cpu, locale)}</td>
        <td className={cell}>{server.node && percentage(server.memory, locale)}</td>
        <td className={cell}>{server.node && <DiskSpace server={server} />}</td>
        <td className={cell}>{server.node && rate(server.receive_bytes_per_second, true)}</td>
        <td className={cell}>{server.node && rate(server.transmit_bytes_per_second, true)}</td>
        <td className={cell}>{server.node && rate(server.read_bytes_per_second)}</td>
        <td className={cell}>{server.node && rate(server.write_bytes_per_second)}</td>
      </>}
      {power && <><td className={cell}>{server.power && (server.watts === null ? missing : `${Math.round(server.watts).toLocaleString(locale)} W`)}
        {server.power_average_seconds && <small className="block text-xs text-muted-foreground">
          {t("average")} · {duration(server.power_average_seconds)}
        </small>}</td>
        <td className={cell}>{server.power && (server.kwh === null ? missing : `${server.kwh.toLocaleString(locale)} kWh`)}</td></>}
    </tr>;
  }
  return <section className={panel}>
    <h2 className="text-xl font-semibold">{t("infrastructure")}</h2>
    {servers.some((s) => s.proxmox) && <p className="mt-1 text-sm text-muted-foreground">{t("vmSource")}</p>}
    <div className="mt-5 overflow-x-auto"><table className="table w-full text-left text-sm">
      <thead className="border-b border-border text-xs uppercase text-muted-foreground"><tr>
        <th className="py-3 pr-4">{t("server")}</th><th>{t("type")}</th>
        {nodes && <>
          <th>{t("status")}</th><th className={cell}>CPU</th><th className={cell}>RAM</th>
          <th className={cell}>{t("diskAvailable")}</th>
          <th className={cell}>{t("receive")}<br />Mbps</th>
          <th className={cell}>{t("transmit")}<br />Mbps</th>
          <th className={cell}>{t("diskRead")}<br />MB/s</th>
          <th className={cell}>{t("diskWrite")}<br />MB/s</th>
        </>}
        {power && <><th className={cell}>{t("power")}</th><th className={cell}>{t("energy")}</th></>}
      </tr></thead>
      <tbody>{servers.filter((s) => !s.host).map((server) => {
        const guests = servers.filter((s) => s.host === server.id);
        return <Fragment key={server.id}>{row(server, guests.length)}
          {expanded.includes(server.id) && guests.map((guest) => row(guest))}
        </Fragment>;
      })}</tbody>
    </table></div>
  </section>;
}
