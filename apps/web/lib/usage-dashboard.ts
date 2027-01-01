import type { DailyModelUsage, UsageDateRange, UserDailyUsage, UsagePerson, UsagePeriod, UsageMetric } from "@/lib/api/usage";

const accountedMetrics = ["tokens", "cost_usd", "usage_cost_usd", "errors"] as const;

function emptyMetric(): UsageMetric {
  return { state: "known", reported_sum: 0, complete_total: 0, known_records: 0, total_records: 0 };
}

function emptyUsage() {
  return {
    requests: 0, errors: 0, total_tokens: 0, cost_usd: 0, usage_cost_usd: 0,
    accounting: { tokens: emptyMetric(), cost_usd: emptyMetric(), usage_cost_usd: emptyMetric(), errors: emptyMetric() },
  };
}

/** Roll up row evidence; older API responses never gain completeness from a numeric zero. */
function addUsage(target: ReturnType<typeof emptyUsage>, entry: UsagePeriod) {
  target.requests += entry.requests;
  target.errors += entry.errors ?? 0;
  target.total_tokens += entry.total_tokens;
  target.cost_usd += entry.cost_usd;
  target.usage_cost_usd += entry.usage_cost_usd ?? 0;
  for (const name of accountedMetrics) {
    const metric = target.accounting[name];
    const source = entry.accounting?.[name];
    metric.reported_sum += source?.reported_sum ?? (name === "tokens" ? entry.total_tokens : entry[name] ?? 0);
    metric.total_records += entry.requests;
    metric.known_records += source?.known_records ?? 0;
    metric.state = metric.known_records === metric.total_records ? "known" : metric.known_records > 0 ? "partial" : "unknown";
    metric.complete_total = metric.state === "known" ? metric.reported_sum : null;
  }
}

export type UsagePreset = "month" | "7d" | "30d" | "last_month" | "custom";
export type PersonMetric = "total_tokens" | "cost_usd" | "usage_cost_usd" | "requests" | "errors";

const DAY_MS = 86_400_000;

function shiftDay(day: string, count: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + count * DAY_MS).toISOString().slice(0, 10);
}

/** Work in API calendar labels, never in the browser's local timezone. */
export function presetRange(today: string, preset: Exclude<UsagePreset, "custom">): UsageDateRange {
  if (preset === "month") return { start: `${today.slice(0, 7)}-01`, end: today };
  if (preset === "7d") return { start: shiftDay(today, -6), end: today };
  if (preset === "30d") return { start: shiftDay(today, -29), end: today };
  const end = shiftDay(`${today.slice(0, 7)}-01`, -1);
  return { start: `${end.slice(0, 7)}-01`, end };
}

export function validRange(range: UsageDateRange, today: string): boolean {
  const days = (Date.parse(range.end) - Date.parse(range.start)) / DAY_MS + 1;
  return Boolean(range.start && range.end) && Number.isInteger(days) &&
    days >= 1 && days <= 3660 && range.end <= today;
}

export function usageSummary(usage: UserDailyUsage) {
  const totals = emptyUsage();
  const models = new Map<string | null, ReturnType<typeof emptyUsage> & DailyModelUsage>();
  const daily = usage.days.map((day) => {
    // Older reports can provide measured rows, but an empty day needs explicit coverage.
    const complete = day.coverage?.complete ?? usage.coverage?.complete ?? (day.models.length > 0);
    const row = { date: day.date, complete, ...emptyUsage() };
    for (const entry of day.models) {
      addUsage(row, entry);
      const billing = entry.billing_classification ?? "unknown";
      const model = models.get(entry.model) ?? {
        model: entry.model, billing_classification: billing, ...emptyUsage(),
      };
      if (model.billing_classification !== billing) model.billing_classification = "mixed";
      addUsage(model, entry);
      models.set(entry.model, model);
    }
    qualify(row, usage.kind === "mcp", row.complete);
    addUsage(totals, row);
    return row;
  });
  const complete = usage.coverage?.complete !== false && daily.every((day) => day.complete);
  qualify(totals, usage.kind === "mcp", complete);
  for (const model of models.values()) qualify(model, usage.kind === "mcp", complete);
  return {
    complete,
    totals,
    models: [...models.values()].sort((a, b) => b.total_tokens - a.total_tokens ||
      (a.model ?? "").localeCompare(b.model ?? "")),
    daily,
  };
}

function qualify(row: ReturnType<typeof emptyUsage>, mcp: boolean, complete: boolean) {
  for (const name of accountedMetrics) {
    if (!complete || (mcp && (name === "tokens" || name === "errors"))) {
      row.accounting[name].state = row.accounting[name].known_records > 0 ? "partial" : "unknown";
      row.accounting[name].complete_total = null;
    }
  }
}

/** Give each displayed series a distinct color, regardless of the chart's ranking order. */
export function modelColors(models: readonly (string | null)[]): Map<string | null, string> {
  const colors = new Map<string | null, string>();
  if (models.includes(null)) colors.set(null, "#5f5f6b");
  const names = [...new Set(models.filter((model): model is string => model !== null))].sort();
  names.forEach((model, index) => {
    const hue = ((232 + index * 137.508) % 360).toFixed(1);
    colors.set(model, `hsl(${hue} 56% ${index % 2 === 0 ? "42" : "48"}%)`);
  });
  return colors;
}

/** One stack per requested model, preserving empty dates and unknown models. */
export function modelTrend(
  usage: UserDailyUsage, models: (string | null)[], metric: PersonMetric,
): ({ date: string } & Record<string, string | number | null>)[] {
  const unsupported = usage.kind === "mcp" && (metric === "total_tokens" || metric === "errors");
  return usage.days.map((day) => ({
    date: day.date,
    ...Object.fromEntries(models.map((model, index) => {
      const entry = day.models.find((item) => item.model === model);
      const unknownZero = metric !== "requests" && entry && !entry[metric] &&
        !entry.accounting?.[metric === "total_tokens" ? "tokens" : metric]?.known_records;
      return [
        `model${String(index)}`,
        unsupported || unknownZero ? null : entry?.[metric] ?? ((day.coverage ?? usage.coverage)?.complete ? 0 : null),
      ];
    })),
  }));
}

/** Highest usage first; the opaque ID gives ties a stable order. */
export function rankPeople(people: UsagePerson[], metric: PersonMetric): UsagePerson[] {
  return [...people].sort((a, b) => (b[metric] ?? 0) - (a[metric] ?? 0) || a.user_id.localeCompare(b.user_id));
}

/** Rank requested models without changing the order used by the stacked trend. */
export function rankModels(models: DailyModelUsage[], metric: PersonMetric): DailyModelUsage[] {
  return [...models].sort((a, b) => (b[metric] ?? 0) - (a[metric] ?? 0) ||
    (a.model ?? "").localeCompare(b.model ?? ""));
}

/** Compare against the largest real value, including USD amounts below one dollar. */
export function usageBarWidth(value: number, largest: number): string {
  if (largest <= 0 || value <= 0) return "0%";
  return `${String(Math.max(2, value / largest * 100))}%`;
}
