import { apiGet, apiPost, apiPut, ApiRequestError } from "./client";

export interface McpSetupTool { name: string; description: string }
export interface McpOperation {
  id: string;
  kind: "publish" | "disable" | "refresh";
  state: "queued" | "applying" | "succeeded" | "failed";
  phase: string;
  error_code: string | null;
  started_at: string;
  updated_at: string;
  actor: string;
}

export interface McpSetupStatus {
  id: string;
  name: string;
  url: string;
  external_urls?: string[];
  credential: { owner: "none" | "shared" | "individual"; required: boolean; method: string };
  oauth_app?: { client_id: string; requires_secret: boolean; redirect_uri: string; revision: number; applied: boolean } | null;
  revision: number;
  selected_tools: string[];
  published_tools: string[];
  enabled: boolean;
  publication_uncertain: boolean;
  published_at: string | null;
  key_configured: boolean;
  refreshed_at: string | null;
  updated_at: string | null;
  operation: McpOperation | null;
  available: boolean;
  tools: McpSetupTool[];
}

export interface McpChange { revision: number; operation_id: string }
export interface McpPublish extends McpChange {
  selected_tools: string[];
  key_action: "keep" | "replace" | "remove";
  api_key: string;
}

export function fetchMcpSetup(signal?: AbortSignal): Promise<McpSetupStatus[]> {
  return apiGet("/admin/mcp", undefined, signal);
}
export function fetchMcpSetupTools(id: string, signal?: AbortSignal): Promise<McpSetupTool[]> {
  return apiGet(`/admin/mcp/${encodeURIComponent(id)}/tools`, undefined, signal);
}
export function publishMcp(id: string, body: McpPublish): Promise<McpOperation> {
  return apiPost(`/admin/mcp/${encodeURIComponent(id)}/publish`, body);
}
export function saveOAuthApp(id: string, body: { client_id: string; client_secret: string; revision: number }): Promise<{revision: number}> {
  return apiPut(`/admin/mcp/${encodeURIComponent(id)}/oauth-app`, body);
}
export function changeMcp(id: string, kind: "disable" | "refresh", body: McpChange): Promise<McpOperation> {
  return apiPost(`/admin/mcp/${encodeURIComponent(id)}/${kind}`, body);
}
export function setupError(error: unknown): string {
  if (error instanceof ApiRequestError) {
    if (error.status === 409) return "changed";
    if (error.status === 401 || error.status === 403) return "denied";
    if (error.status === 422) return "invalid";
  }
  return "unavailable";
}

const ERRORS: Record<string, string> = {
  "api-key-required": "enterKey",
  "key-entry-required": "repeatKey",
  "activation-timeout": "keyWait",
  "credential-store-unavailable": "storeFailed",
  "credential-changed": "keyChanged",
  "tools-changed-refresh-required": "toolsChanged",
  "refresh-failed": "refreshFailed",
  "refresh-interrupted": "interrupted",
  "discovery-retry-required": "retryLater",
  "native-unavailable": "serviceDown",
  "publication-unconfirmed": "notConfirmed",
};

export function operationMessage(server: McpSetupStatus): string {
  const operation = server.operation;
  if (!operation) return "";
  if (operation.state === "failed") return ERRORS[operation.error_code ?? ""] ?? "failed";
  if (operation.state === "succeeded") {
    if (operation.kind === "disable") return "serverDisabled";
    if (operation.kind === "refresh") return "refreshed";
    return server.enabled ? "publishedDone" : "configured";
  }
  if (operation.phase === "waiting-for-key-activation") return "waiting";
  return operation.kind === "disable" ? "disabling" : operation.kind === "refresh" ? "refreshing" : "publishing";
}
