/** Typed API wrapper for per-user call, token, and cost usage. */

import { apiGet } from "@/lib/api/client";
import { gatewayParams } from "@/lib/api/gateway-metadata";
import type { GatewayFilters, GatewayMetadata } from "@/lib/api/gateway-metadata";

export type UsageKind = "llm" | "mcp";
export interface UsageCoverage {
  complete: boolean;
  stale: boolean;
  provisional: boolean;
  estimated: boolean;
  refreshed_at: string | null;
}

export interface UsageMetric {
  state: "known" | "partial" | "unknown";
  reported_sum: number;
  complete_total: number | null;
  known_records: number;
  total_records: number;
}

export interface UsageAccounting {
  tokens: UsageMetric;
  cost_usd: UsageMetric;
  usage_cost_usd?: UsageMetric;
}

/** Aggregated usage for a calendar or rolling period. */
export interface UsagePeriod {
  requests: number;
  total_tokens: number;
  cost_usd: number;
  usage_cost_usd?: number;
  request_scope?: "llm_records" | "mcp_calls";
  accounting?: UsageAccounting;
}

export interface DailyModelUsage extends UsagePeriod {
  model: string | null;
  billing_classification?: GatewayMetadata["billing_classification"] | "mixed" | null;
}

export interface UserDailyUsage {
  timezone: string;
  start_date: string;
  end_date: string;
  today: string;
  kind?: UsageKind;
  coverage?: UsageCoverage;
  days: { date: string; models: DailyModelUsage[]; coverage?: UsageCoverage }[];
}

export interface UsageDateRange {
  start: string;
  end: string;
}

export interface UsagePerson extends UsagePeriod {
  user_id: string;
}

export interface UsagePeople {
  timezone: string;
  start_date: string;
  end_date: string;
  users: UsagePerson[];
}

export interface UsageSource extends UsagePeriod {
  id: string | null;
  kind: string | null;
  name?: string | null;
  name_status?: "not_looked_up" | "unavailable" | "resolved";
}

export interface UsageByEvidence extends UsagePeriod, Pick<GatewayMetadata, "identity_source" | "identity_assurance" | "identity_mode"> {
  credential_kind: string | null;
  transport: "http" | "sse" | "websocket" | null;
  provider_outcome: "completed" | "failed" | "incomplete" | "cancelled" | "unknown" | null;
  validation: "accepted" | "rejected" | "unknown" | null;
  delivery: "delivered" | "partial" | "withheld" | "failed" | "unknown" | null;
  usage_evidence: "validated" | "unavailable" | "unvalidated" | null;
}

export interface InspectionCounts {
  user_id: string;
  identity_source: NonNullable<GatewayMetadata["identity_source"]>;
  identity_assurance: NonNullable<GatewayMetadata["identity_assurance"]>;
  identity_mode: GatewayMetadata["identity_mode"];
  credential_kind: "personal" | "managed" | null;
  transport: "http" | "sse" | "websocket";
  blocked: number;
  validated: number;
  interrupted: number;
  failed: number;
  incomplete: number;
}

export interface InspectionReport {
  coverage: UsageCoverage;
  rows: InspectionCounts[];
}

export interface UsagePersonSources {
  user_id: string | null;
  total: UsagePeriod;
  evidence: UsageByEvidence[];
  apps: UsageSource[];
  credentials: UsageSource[];
}

export interface UsageSources {
  timezone: string;
  start_date: string;
  end_date: string;
  apps: UsageSource[];
  credentials: UsageSource[];
  origins: UsageSource[];
  evidence: UsageByEvidence[];
  people: UsagePersonSources[];
  inspection: InspectionReport | null;
  key_name_enrichment?: {
    eligible_keys: number;
    looked_up_keys: number;
    named_keys: number;
    limit_reached: boolean;
    lookup_failed: boolean;
  };
}

/** Self-or-admin scope is enforced by the API, including identifier discovery. */
export function fetchUsageSources(userId: string | null, range: UsageDateRange, signal?: AbortSignal, filters: GatewayFilters = {}, kind: UsageKind = "llm"): Promise<UsageSources> {
  const path = userId === null ? "/usage/sources" : `/users/${encodeURIComponent(userId)}/usage/sources`;
  return apiGet<UsageSources>(path, { ...range, ...gatewayParams(filters), kind }, signal);
}

/** Omit the range to use the server's last 30 calendar days, including today. */
export function fetchUserDailyUsage(
  userId: string,
  range?: UsageDateRange,
  signal?: AbortSignal,
  filters: GatewayFilters = {},
  kind: UsageKind = "llm",
): Promise<UserDailyUsage> {
  const path = `/users/${encodeURIComponent(userId)}/usage/daily`;
  const params = { ...range, ...gatewayParams(filters), kind };
  return signal ? apiGet<UserDailyUsage>(path, params, signal) : apiGet<UserDailyUsage>(path, params);
}

/** Only usage admins can request an unfiltered aggregation. */
export function fetchAllDailyUsage(
  range?: UsageDateRange,
  signal?: AbortSignal,
  filters: GatewayFilters = {},
  kind: UsageKind = "llm",
): Promise<UserDailyUsage> {
  return apiGet<UserDailyUsage>(
    "/usage/daily",
    { ...range, ...gatewayParams(filters), kind },
    signal,
  );
}

/** Active principals for the admin selector and per-person breakdown. */
export function fetchUsagePeople(range: UsageDateRange, signal?: AbortSignal, filters: GatewayFilters = {}, kind: UsageKind = "llm"): Promise<UsagePeople> {
  return apiGet<UsagePeople>("/usage/people", { ...range, ...gatewayParams(filters), kind }, signal);
}
