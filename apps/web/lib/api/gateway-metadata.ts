/** Exact normalized metadata filters; the server always supplies the principal. */
export interface GatewayFilters {
  app_id?: string;
  credential_id?: string;
  credential_kind?: string;
  identity_source?: string;
  identity_assurance?: string;
  identity_mode?: string;
  entry_mode?: string;
  transport?: string;
  destination_kind?: string;
  destination_id?: string;
  provider_id?: string;
  binding_id?: string;
  protocol_profile?: string;
  operation_id?: string;
  provider_credential_source?: string;
  policy_revision?: string;
  requested_model?: string;
  resolved_model?: string;
  billing_classification?: string;
  request_id?: string;
}

export interface GatewayMetadata {
  identity_source: "keycloak-jwt" | "neurwerk-api-key" | "github-account" | null;
  identity_assurance: "authenticated" | "provider-attributed" | null;
  identity_mode: "linked" | "provider" | null;
  entry_mode: string | null;
  destination_kind: string | null;
  destination_id: string | null;
  provider_id: string | null;
  binding_id: string | null;
  protocol_profile: string | null;
  operation_id: string | null;
  provider_credential_source: string | null;
  policy_revision: string | null;
  requested_model: string | null;
  resolved_model: string | null;
  request_text_inspection: "scanned" | "cached_decision" | "not_scanned" | "disabled" | "unknown";
  dispatch_binding_id: string | null;
  dispatch_destination_id: string | null;
  dispatch_attempted: boolean | null;
  request_outcome: "http_error" | "gateway_error" | "unknown";
  target_credential_mode: "global" | "override" | "none" | "unknown";
  billing_classification: "global_api" | "override_api" | "subscription" | "self_hosted" | "unknown";
  request_id: string | null;
  token_usage_known: boolean | null;
  cost_known: boolean | null;
}

export function gatewayParams(filters: GatewayFilters): Record<string, string> {
  return Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== ""));
}
