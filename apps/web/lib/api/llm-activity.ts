import { apiPost } from "@/lib/api/client";
import type { GatewayFilters, GatewayMetadata } from "@/lib/api/gateway-metadata";
import { gatewayParams } from "@/lib/api/gateway-metadata";
import type { UsageAccounting } from "@/lib/api/usage";

interface ActivityBase {
  id: string;
  startTime: string;
  durationMs: number | null;
  sessionId: string | null;
  metadata: Record<string, unknown>;
  tokens: number | null;
  costUsd: number | null;
  gateway?: GatewayMetadata;
  accounting?: UsageAccounting;
}

export interface LlmExchange extends ActivityBase {
  type: "GENERATION";
  name: string | null;
  model: string | null;
  level: string | null;
  input: string | null;
  output: string | null;
}

export interface McpCall extends ActivityBase {
  type: "TOOL";
  server: string | null;
  tool: string;
  parameters: string | null;
  result: string | null;
  status: string | null;
}

export type Activity = LlmExchange | McpCall;
export type ActivityType = "all" | "llm" | "mcp";

export interface ActivityFilters extends GatewayFilters {
  q: string;
  type?: ActivityType;
  start?: string;
  end?: string;
  cursor?: string;
}

export interface ActivityPage {
  items: Activity[];
  cursor: string | null;
  start: string;
  end: string;
}

/** The server derives the owner and returns at most ten records per page. */
export function fetchLlmActivity(filters: ActivityFilters): Promise<ActivityPage> {
  const { q, cursor, ...rest } = filters;
  return apiPost<ActivityFilters, ActivityPage>("/me/llm-activity", { q, cursor, ...gatewayParams(rest) });
}
