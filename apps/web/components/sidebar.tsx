"use client";

import {
  Activity,
  BarChart3,
  BellRing,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Code2,
  Download,
  FileSearch,
  KeyRound,
  LogOut,
  Network,
  Plug,
  ScrollText,
  Settings,
  Shield,
  ShieldCheck,
  User,
  Users,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useAuth } from "react-oidc-context";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import type { VersionInfo } from "@/lib/api/version";
import { useVerifiedSession } from "@/lib/auth/session-context";
import { fetchVersion } from "@/lib/api/version";
import { fetchGatewayTrust } from "@/lib/api/gateway";
import {
  useCurrentUserId,
  useIsKeycloakAdmin,
  useIsOpensearchAdmin,
  useIsPiiAdmin,
} from "@/lib/auth/roles";

interface NavItemsProps {
  collapsed: boolean;
  onExpand: () => void;
}

function NavItems({ collapsed, onExpand }: NavItemsProps) {
  const t = useTranslations("nav");
  const pathname = usePathname();
  const auth = useAuth();
  const isAdmin = useIsKeycloakAdmin();
  const isOpensearchAdmin = useIsOpensearchAdmin();
  const isPiiAdmin = useIsPiiAdmin();
  const currentUserId = useCurrentUserId();
  const session = useVerifiedSession();
  const llmLogsAvailable = session.llm_logs_available;
  const [certificateAvailable, setCertificateAvailable] = useState(false);
  useEffect(() => {
    if (session.gateway_trust_available === false) {
      setCertificateAvailable(false);
      return;
    }
    const controller = new AbortController();
    fetchGatewayTrust(controller.signal)
      .then((manifest) => {
        const current = manifest.versions.find((item) => item.version === manifest.current_version);
        setCertificateAvailable(!!current?.certificates.length);
      })
      .catch(() => { if (!controller.signal.aborted) setCertificateAvailable(false); });
    return () => { controller.abort(); };
  }, [session.gateway_trust_available]);
  const isMcpAdmin = session.realm_roles.includes("mcp-admin") &&
    (session.mcp_setup_available || (session.mcp_catalog_available && process.env.NEXT_PUBLIC_STUDIO_MCP_PREVIEW === "true"));
  const configurationActive = ["/policy-engine", "/notices", "/api-keys", "/mcp"].includes(pathname);
  const [configurationOpen, setConfigurationOpen] = useState(configurationActive);
  const documentationActive = pathname.startsWith("/documentation/");
  const [developersOpen, setDevelopersOpen] = useState(documentationActive);

  return (
    <>
      {/* Main navigation */}
      <nav aria-label={t("main")} className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2">
        <Link
          href="/usage"
          aria-label={t("usage")}
          aria-current={pathname === "/usage" ? "page" : undefined}
          className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
            pathname === "/usage"
              ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
              : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
          }`}
        >
          <BarChart3 className="h-5 w-5 shrink-0" />
          {!collapsed && <span className="hidden sm:inline">{t("usage")}</span>}
        </Link>
        {llmLogsAvailable && (
          <Link
            href="/llm-activity"
            aria-label={t("logsMcp")}
            aria-current={pathname === "/llm-activity" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/llm-activity"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <ScrollText className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("logsMcp")}</span>}
          </Link>
        )}
        {certificateAvailable && (
          <Link href="/forward-proxy" aria-label={t("proxy")}
            aria-current={pathname === "/forward-proxy" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/forward-proxy"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}>
            <ShieldCheck className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("proxy")}</span>}
          </Link>
        )}
        {session.downloads_available && (
          <Link
            href="/downloads"
            aria-label={t("downloads")}
            aria-current={pathname === "/downloads" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/downloads"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <Download className="h-5 w-5 shrink-0" aria-hidden="true" />
            {!collapsed && <span className="hidden sm:inline">{t("downloads")}</span>}
          </Link>
        )}
        <div role="separator" aria-label={t("documentation")} className="mx-3 my-3 flex items-center gap-2">
          <span className="h-px flex-1 bg-sidebar-border" aria-hidden />
          {!collapsed && <span className="hidden text-[10px] font-semibold uppercase tracking-wider text-sidebar-foreground/50 sm:inline">{t("documentation")}</span>}
          {!collapsed && <span className="hidden h-px flex-1 bg-sidebar-border sm:block" aria-hidden />}
        </div>
        <button type="button" aria-label={t("developers")} aria-expanded={developersOpen}
          aria-controls="sidebar-developers"
          onClick={() => {
            if (collapsed) {
              onExpand();
              setDevelopersOpen(true);
            } else {
              setDevelopersOpen(!developersOpen);
            }
          }}
          className={`flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
            documentationActive
              ? "text-sidebar-accent-foreground font-medium"
              : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
          }`}>
          <Code2 className="h-5 w-5 shrink-0" />
          {!collapsed && <span className="hidden flex-1 text-left sm:inline">{t("developers")}</span>}
          {!collapsed && (developersOpen ? <ChevronDown className="hidden h-4 w-4 sm:block" /> : <ChevronRight className="hidden h-4 w-4 sm:block" />)}
        </button>
        <div id="sidebar-developers" hidden={!developersOpen} className={collapsed ? "" : "sm:pl-5"}>
          <Link href="/documentation/developers/endpoints" aria-label={t("endpoints")}
            aria-current={pathname === "/documentation/developers/endpoints" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/documentation/developers/endpoints"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}>
            <Network className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("endpoints")}</span>}
          </Link>
        </div>
        {(isAdmin || isOpensearchAdmin || isMcpAdmin || session.monitoring_available) && (
          <div role="separator" aria-label={t("admin")} className="mx-3 my-3 flex items-center gap-2">
            <span className="h-px flex-1 bg-sidebar-border" aria-hidden />
            {!collapsed && <span className="hidden text-[10px] font-semibold uppercase tracking-wider text-sidebar-foreground/50 sm:inline">{t("admin")}</span>}
            {!collapsed && <span className="hidden h-px flex-1 bg-sidebar-border sm:block" aria-hidden />}
          </div>
        )}
        {session.monitoring_available && (
          <Link
            href="/monitoring"
            aria-label={t("monitoring")}
            aria-current={pathname === "/monitoring" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/monitoring"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <Activity className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("monitoring")}</span>}
          </Link>
        )}
        {isAdmin && (
          <Link
            href="/users"
            aria-label={t("users")}
            aria-current={pathname === "/users" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/users"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <Users className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("users")}</span>}
          </Link>
        )}
        {isOpensearchAdmin && (
          <Link
            href="/logs"
            aria-label={t("logs")}
            aria-current={pathname === "/logs" ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === "/logs"
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <FileSearch className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("logs")}</span>}
          </Link>
        )}
        {isMcpAdmin && (
            <Link href="/admin/mcp" aria-label={t("setup")}
              aria-current={pathname === "/admin/mcp" ? "page" : undefined}
              className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                pathname === "/admin/mcp"
                  ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                  : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
              }`}>
              <Settings className="h-5 w-5 shrink-0" />
              {!collapsed && <span className="hidden sm:inline">{t("setup")}</span>}
            </Link>
          )}
      </nav>

      {/* Settings */}
      <div className="border-t border-sidebar-border p-2">
        {!collapsed && (
          <p className="hidden px-3 pb-1 text-xs font-semibold uppercase tracking-wider text-sidebar-foreground/50 sm:block">
            {t("settings")}
          </p>
        )}
        {currentUserId && (
          <Link
            href={`/users/${currentUserId}`}
            aria-label={t("profile")}
            aria-current={pathname === `/users/${currentUserId}` ? "page" : undefined}
            className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
              pathname === `/users/${currentUserId}`
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
            }`}
          >
            <User className="h-5 w-5 shrink-0" />
            {!collapsed && <span className="hidden sm:inline">{t("profile")}</span>}
          </Link>
        )}
        {currentUserId && (
          <>
            <button
              type="button"
              onClick={() => {
                if (collapsed) {
                  onExpand();
                  setConfigurationOpen(true);
                } else {
                  setConfigurationOpen(!configurationOpen);
                }
              }}
              aria-expanded={configurationOpen}
              aria-controls="sidebar-configuration"
              aria-label={t("configuration")}
              className={`flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                configurationActive
                  ? "text-sidebar-accent-foreground font-medium"
                  : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
              }`}
            >
              <Settings className="h-5 w-5 shrink-0" />
              {!collapsed && (
                <>
                  <span className="hidden flex-1 text-left sm:inline">{t("configuration")}</span>
                  {configurationOpen ? (
                    <ChevronDown className="hidden h-4 w-4 sm:block" />
                  ) : (
                    <ChevronRight className="hidden h-4 w-4 sm:block" />
                  )}
                </>
              )}
            </button>
            <div
              id="sidebar-configuration"
              hidden={!configurationOpen}
              className={collapsed ? "" : "sm:pl-5"}
            >
              {session.notice_preferences_available && (
                <Link href="/notices" aria-label={t("notices")}
                  aria-current={pathname === "/notices" ? "page" : undefined}
                  className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                    pathname === "/notices"
                      ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                      : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
                  }`}>
                  <BellRing className="h-5 w-5 shrink-0" />
                  {!collapsed && <span className="hidden sm:inline">{t("notices")}</span>}
                </Link>
              )}
              {session.mcp_catalog_available && (
                <Link href="/mcp" aria-label={t("mcp")}
                  aria-current={pathname === "/mcp" ? "page" : undefined}
                  className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                    pathname === "/mcp"
                      ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                      : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
                  }`}>
                  <Plug className="h-5 w-5 shrink-0" />
                  {!collapsed && <span className="hidden sm:inline">{t("mcp")}</span>}
                </Link>
              )}
              <Link href="/api-keys" aria-label={t("keys")}
                aria-current={pathname === "/api-keys" ? "page" : undefined}
                className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                  pathname === "/api-keys"
                    ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                    : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
                }`}>
                <KeyRound className="h-5 w-5 shrink-0" />
                {!collapsed && <span className="hidden sm:inline">{t("keys")}</span>}
              </Link>
              {isPiiAdmin && (
                <Link href="/policy-engine" aria-label={t("pii")}
                  aria-current={pathname === "/policy-engine" ? "page" : undefined}
                  className={`flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors ${
                    pathname === "/policy-engine"
                      ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                      : "text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
                  }`}>
                  <Shield className="h-5 w-5 shrink-0" />
                  {!collapsed && <span className="hidden sm:inline">{t("pii")}</span>}
                </Link>
              )}
            </div>
          </>
        )}
        <button
          type="button"
          onClick={() => auth.signoutRedirect()}
          className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm text-sidebar-foreground/70 transition-colors hover:bg-sidebar-accent/50 hover:text-sidebar-foreground"
          aria-label={t("logout")}
        >
          <LogOut className="h-5 w-5 shrink-0" />
          {!collapsed && <span className="hidden sm:inline">{t("logout")}</span>}
        </button>
      </div>
    </>
  );
}

function VersionFooter({ collapsed }: { collapsed: boolean }) {
  const [version, setVersion] = useState<VersionInfo | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchVersion()
      .then((v) => {
        if (!cancelled) setVersion(v);
      })
      .catch(() => {
        // Silently ignore — version is non-essential.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (!version) return null;

  return (
    <div className="border-t border-sidebar-border p-2">
      <div
        className={`flex items-center text-[10px] text-sidebar-foreground/40 ${
          collapsed ? "justify-center" : "px-3"
        }`}
        title={`neurwerk studio v${version.version}`}
      >
        {collapsed ? (
          <span className="font-mono">v{version.version.split(".")[0]}</span>
        ) : (
          <span className="hidden font-mono sm:inline">v{version.version}</span>
        )}
      </div>
    </div>
  );
}

export function Sidebar() {
  const t = useTranslations("nav");
  const [collapsed, setCollapsed] = useState(false);

  return (
    <aside
      aria-label={t("navigation")}
      className={`flex shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-all duration-200 ${
        collapsed ? "w-16" : "w-16 sm:w-60"
      }`}
    >
      {/* Header */}
      <div className="flex h-16 items-center justify-between border-b border-sidebar-border px-3 sm:px-4">
        {!collapsed && (
          <div className="hidden items-center gap-2.5 sm:flex" aria-label="neurwerk studio">
            <span className="text-base tracking-tight text-[#0a0a1a]" aria-hidden="true">
              <strong className="font-bold">neur</strong><span className="font-light text-[#6b6f88]">werk</span>
            </span>
            <span className="h-5 w-px bg-sidebar-border" aria-hidden="true" />
            <span className="text-xs font-medium tracking-wide text-sidebar-foreground/70">studio</span>
          </div>
        )}
        <button
          type="button"
          onClick={() => {
            setCollapsed(!collapsed);
          }}
          className="ml-auto rounded-md p-1.5 text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
          aria-label={collapsed ? t("expand") : t("collapse")}
        >
          {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
        </button>
      </div>

      <NavItems collapsed={collapsed} onExpand={() => setCollapsed(false)} />

      <VersionFooter collapsed={collapsed} />
    </aside>
  );
}
