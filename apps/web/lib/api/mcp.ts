import { apiGet, apiPost } from "./client";
import { ApiRequestError } from "./client";

export interface McpCatalogEntry {
  id: string;
  name: string;
  authentication_model: "no-authentication" | "shared-authentication" | "individual-authentication";
  permitted: boolean;
  connection_status: "status unavailable" | null;
  publication?: McpPublicationStatus | null;
}

export interface McpPublicationStatus {
  state: "pending-discovery" | "published" | "error" | "unavailable";
  checked_at: string | null;
  error_code: string | null;
}

export function fetchMcpConnection(id: string): Promise<McpConnectionStatus> {
  return apiGet<McpConnectionStatus>(`/me/mcp/${encodeURIComponent(id)}/status`);
}

export function fetchMcpCatalog(): Promise<McpCatalogEntry[]> {
  return apiGet<McpCatalogEntry[]>("/me/mcp/catalog");
}

export interface McpConnectionStatus {
  status: "connected" | "refresh pending" | "connect required" | "status unavailable";
  checked_at: string | null;
  retry_after: number | null;
  message: string | null;
}

export interface McpConnectResponse {
  authorization_url: string;
  callback_origin: string;
}

export function fetchMcpConnections(): Promise<Record<string, McpConnectionStatus>> {
  return apiPost<Record<string, never>, Record<string, McpConnectionStatus>>("/me/mcp/connections", {});
}

export interface McpCheck {
  name: string;
  tool: string;
  arguments: Record<string, unknown>;
  display: { label: string; field: string } | null;
}

export interface McpTool {
  name: string;
  description: string;
  checks: Record<string, McpCheck>;
}

export interface McpCheckResult {
  status: "passed" | "failed";
  checked_at: string;
  result: string;
  display_label: string | null;
  display_value: string | null;
}

export function fetchMcpTools(id: string, signal?: AbortSignal): Promise<McpTool[]> {
  return apiPost<Record<string, never>, McpTool[]>(`/me/mcp/${encodeURIComponent(id)}/tools`, {}, signal);
}

export function runMcpCheck(id: string, checkId: string, signal?: AbortSignal): Promise<McpCheckResult> {
  return apiPost<Record<string, never>, McpCheckResult>(
    `/me/mcp/${encodeURIComponent(id)}/checks/${encodeURIComponent(checkId)}`,
    {},
    signal,
  );
}

export function mcpError(error: unknown): string {
  if (error instanceof ApiRequestError) {
    if (error.status === 502) {
      switch (error.errorCode) {
        case "mcp-native-rejected":
          return "rejected";
        case "mcp-native-configuration-error":
          return "configError";
        case "mcp-native-unavailable":
          return "serviceUnavailable";
        case "mcp-native-check-failed":
          return "checkError";
      }
    }
    if (error.status === 429)
      return "rate";
    if (error.status === 401 || error.status === 403)
      return "denied";
    if (error.status === 404) return "notAvailable";
  }
  return "checkUnavailable";
}

export function connectMcp(id: string): Promise<McpConnectResponse> {
  return apiPost<Record<string, never>, McpConnectResponse>(
    `/me/mcp/${encodeURIComponent(id)}/connect`,
    {},
  );
}
