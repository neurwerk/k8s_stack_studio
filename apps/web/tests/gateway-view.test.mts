import assert from "node:assert/strict";
import { test } from "node:test";
import type { GatewayDestination, GatewayEndpoint, GatewayView, TrustCertificate } from "../lib/api/gateway";
import { certificateValidity, isAggregateChatOperation, observationsCurrent, observedHealth } from "../lib/gateway-view.ts";
import { modelTrend, usageSummary } from "../lib/usage-dashboard.ts";
import type { UserDailyUsage } from "../lib/api/usage";

const now = Date.parse("2026-10-14T12:00:00Z");
function view(): GatewayView {
  return {
    catalog: { schema_version: 3, catalog_revision: "catalog", policy_revision: "policy",
      "self-hosted-api-providers": [], "external-api-providers": [], "external-subscription-providers": [], "mcp-servers": [],
      profiles: [{ id: "profile", revision: "new", limitations: [], operations: [] }] },
    status: { state: "current", reason: null, catalog_revision: "catalog", applied_policy_revision: "policy",
      observed_at: "2026-10-14T11:59:00Z", valid_until: "2026-10-14T12:01:00Z",
      endpoints: [{ id: "api", state: "available" }], profiles: [{ id: "profile", revision: "new", state: "available" }] },
  };
}

void test("the Developers reference documents projected chat only under the aggregate", () => {
  const model: GatewayDestination = {
    id: "self-hosted/example", kind: "model", display_name: "Example", provider_id: null, model: null,
    endpoint_ids: ["api-local"], profile_ids: ["openai-chat-completions-v1"], required_permissions: [],
    credential_modes: [{ source: "none", required_permissions: [] }],
  };
  const exact: GatewayEndpoint = {
    id: "api-local", url: "https://gateway.example/self-hosted/api/v1/chat/completions",
    entry_mode: "api", caller_auth_modes: ["neurwerk_bearer"], identity_header: "Authorization",
    provider_credential_source: "none",
  };
  const aggregate: GatewayEndpoint = {
    ...exact, id: "api-self-hosted", url: "https://gateway.example/self-hosted/api/v1/",
    projection_destination_ids: [model.id],
  };
  assert.equal(isAggregateChatOperation(exact, aggregate, [model]), true);
  assert.equal(isAggregateChatOperation(aggregate, aggregate, [model]), false);
  assert.equal(isAggregateChatOperation(exact, undefined, [model]), false);
  assert.equal(isAggregateChatOperation(exact, { ...aggregate, projection_destination_ids: [] }, [model]), false);
  assert.equal(isAggregateChatOperation(exact, { ...aggregate, caller_auth_modes: ["oidc_bearer"] }, [model]), false);
});

void test("health expires in an open page and never follows desired configuration or a mismatched revision", () => {
  const data = view();
  assert.equal(observedHealth(data, "endpoints", "api", now), "available");
  assert.equal(observedHealth(data, "endpoints", "missing", now), "unknown");
  assert.equal(observationsCurrent(data, now + 60_000), false);
  assert.equal(observedHealth(data, "endpoints", "api", now + 60_000), "unknown");
  assert.equal(observedHealth(data, "profiles", "profile", now), "available");
  const profile = data.catalog.profiles[0];
  assert.ok(profile);
  profile.revision = "next";
  assert.equal(observedHealth(data, "profiles", "profile", now), "unknown");
  data.status.applied_policy_revision = "old";
  assert.equal(observedHealth(data, "endpoints", "api", now), "unknown");
  data.status.applied_policy_revision = "policy";
  data.status.observed_at = "2026-10-15T12:00:00Z";
  assert.equal(observedHealth(data, "endpoints", "api", now), "unknown");
});

void test("trust publication and active state do not hide expired or invalid certificate dates", () => {
  const root: TrustCertificate = { fingerprint_sha256: "a".repeat(64), purpose: "inspection-root", state: "active",
    not_before: "2026-10-14T11:00:00Z", not_after: "2026-10-14T13:00:00Z" };
  assert.equal(certificateValidity(root, now), "Within validity dates");
  assert.equal(certificateValidity(root, now + 3_600_000), "Expired");
  assert.equal(certificateValidity(root, now - 3_600_001), "Not yet valid");
  assert.equal(certificateValidity({ ...root, not_after: "invalid" }, now), "Validity unknown");
});

void test("usage rollups preserve partial evidence and older responses never imply free usage", () => {
  const metric = { state: "known" as const, reported_sum: 0, complete_total: 0, known_records: 2, total_records: 2 };
  const model = { model: "example", requests: 2, total_tokens: 0, cost_usd: 0 };
  const accounting = { tokens: metric, cost_usd: metric };
  const coverage = { complete: true, stale: false, provisional: false, estimated: false, refreshed_at: null };
  const usage: UserDailyUsage = {
    timezone: "UTC", start_date: "2026-10-01", end_date: "2026-10-07", today: "2026-10-14",
    days: [
      { date: "2026-10-01", models: [{ ...model, errors: 0, accounting: { ...accounting, errors: metric } }] },
      { date: "2026-10-02", models: [{ model: "example", requests: 1, total_tokens: 8, cost_usd: 0.25 }] },
      { date: "2026-10-03", models: [{ ...model, errors: 0, accounting: {
        ...accounting, errors: { ...metric, state: "unknown", known_records: 0, complete_total: null },
      } }] },
      { date: "2026-10-04", models: [{ ...model, errors: 1, accounting: {
        ...accounting, errors: { ...metric, state: "partial", known_records: 1, reported_sum: 1, complete_total: null },
      } }] },
      { date: "2026-10-05", models: [{ ...model, errors: 2, accounting: {
        ...accounting, errors: { ...metric, reported_sum: 2, complete_total: 2 },
      } }] },
      { date: "2026-10-06", models: [], coverage },
      { date: "2026-10-07", models: [], coverage: { ...coverage, complete: false } },
    ],
  };
  const result = usageSummary(usage);
  assert.equal(result.totals.requests, 9);
  assert.equal(result.totals.accounting.tokens.state, "partial");
  assert.equal(result.totals.accounting.tokens.complete_total, null);
  assert.equal(result.totals.accounting.tokens.reported_sum, 8);
  assert.equal(result.models[0]?.accounting.cost_usd.state, "partial");
  assert.equal(result.daily[0]?.accounting.cost_usd.complete_total, 0);
  assert.equal(result.daily[1]?.accounting.cost_usd.state, "unknown");
  assert.equal(result.daily[1].accounting.cost_usd.complete_total, null);
  assert.equal(result.totals.errors, 3);
  assert.equal(result.models[0].accounting.errors.state, "partial");
  assert.equal(result.totals.accounting.errors.known_records, 5);
  assert.equal(result.daily[3]?.accounting.errors.state, "partial");
  assert.deepEqual(result.daily.map((day) => day.accounting.errors.complete_total), [0, null, null, null, 2, 0, null]);
  assert.deepEqual(modelTrend(usage, ["example"], "errors").map((day) => day.model0), [0, null, null, 1, 2, 0, null]);
});
