import type { Language } from "@/lib/language";
import { apiGet } from "./client";

export interface VerifiedSession {
  subject: string;
  language?: Language | null;
  realm_roles: string[];
  agentgateway_roles: string[];
  notice_preferences_available: boolean;
  llm_logs_available: boolean;
  downloads_available?: boolean;
  monitoring_available?: boolean;
  monitoring_usage_available?: boolean;
  gateway_trust_available?: boolean;
  mcp_catalog_available?: boolean;
  mcp_connections_available?: boolean;
  mcp_setup_available?: boolean;
}

export async function fetchSession(): Promise<VerifiedSession> {
  return apiGet<VerifiedSession>("/session");
}
