import { useLocale, useTranslations } from "next-intl";
import type { UsageMetric } from "@/lib/api/usage";

export function AccountingValue({ metric, reported, currency = false }: {
  metric?: UsageMetric; reported: number; currency?: boolean;
}) {
  const t = useTranslations("usage");
  const locale = useLocale();
  const format = (value: number) => new Intl.NumberFormat(locale, currency
    ? { style: "currency", currency: "USD", maximumFractionDigits: 6 } : {}).format(value);
  const complete = metric?.state === "known" ? metric.complete_total : null;
  const value = complete ?? ((metric?.known_records ?? 0) > 0 || (metric?.reported_sum ?? reported) !== 0
    ? metric?.reported_sum ?? reported : null);
  if (value === null) return <span className="text-muted-foreground">{t("unknown")}</span>;
  return <span>
    {format(value)}
    {metric?.state !== "known" && <small className="block text-xs text-muted-foreground">
      {t(metric?.state === "partial" ? "statePartial" : "stateUnknown")}
    </small>}
  </span>;
}
