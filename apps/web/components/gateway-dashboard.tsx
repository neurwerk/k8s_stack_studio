"use client";

import { useTranslations } from "next-intl";
import { useEffect, useMemo, useRef, useState } from "react";
import { fetchGateway } from "@/lib/api/gateway";
import type { GatewayDestination, GatewayProfile, GatewayView } from "@/lib/api/gateway";
import { useVerifiedSession } from "@/lib/auth/session-context";
import { diarizationProfile, jsonBody, nativeOperations } from "@/lib/gateway-operations";
import type { ApiOperation } from "@/lib/gateway-operations";
import { isAggregateChatOperation } from "@/lib/gateway-view";

const groups = [
  ["self-hosted-api-providers", "selfHosted"],
  ["external-api-providers", "externalApi"],
  ["external-subscription-providers", "externalSubs"],
  ["mcp-servers", "mcpServers"],
] as const;

const providerKeyPages: Record<string, string> = {
  openrouter: "https://openrouter.ai/settings/keys",
  deepseek: "https://platform.deepseek.com/api_keys",
  openai: "https://platform.openai.com/api-keys",
  anthropic: "https://platform.claude.com/docs/en/get-api-key",
};

type Translate = ReturnType<typeof useTranslations>;

function operations(
  t: Translate,
  destinations: GatewayDestination[], catalogProfiles: GatewayProfile[], projected: boolean, exactChat: boolean,
): ApiOperation[] {
  const profiles = new Set(destinations.flatMap((destination) => destination.profile_ids));
  const supports = (profileId: string, operationId: string) => catalogProfiles.some((profile) => profile.id === profileId &&
    profile.operations.some((operation) => operation.id === operationId && operation.support !== "unsupported"));
  if (destinations.some((destination) => destination.kind === "mcp") && supports("mcp-streamable-http-v1", "exchange")) {
    return [
      { method: "post", path: "", summary: t("listCall"), description: t("listHelp"),
        parameters: [{ name: "Accept", in: "header", schema: { type: "string", default: "application/json, text/event-stream" }, description: t("accept") }],
        body: jsonBody({ jsonrpc: { type: "string", enum: ["2.0"], description: t("jsonRpc") }, id: { description: t("id"), oneOf: [{ type: "string" }, { type: "integer" }] }, method: { type: "string", enum: ["tools/list", "tools/call"], description: t("listFirst") }, params: { type: "object", additionalProperties: true, description: t("args") } }, ["jsonrpc", "id", "method"], { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }) },
    ];
  }
  const result: ApiOperation[] = [];
  if (projected || (!exactChat && profiles.has("openai-model-discovery-v1") && supports("openai-model-discovery-v1", "list"))) {
    result.push({ method: "get", path: "/models", summary: t("listModels") });
  }
  if (projected || (!exactChat && profiles.has("openai-model-discovery-v1") && supports("openai-model-discovery-v1", "retrieve"))) {
    result.push({ method: "get", path: "/models/{model}", summary: t("getModel") });
  }
  const models = destinations.filter((destination) => destination.kind === "model").map((destination) => destination.model ?? destination.id);
   const model = { type: "string", enum: models, description: t("modelId") };
  const sampleModel = models[0] ?? "select-a-model";
  if (profiles.has("openai-chat-completions-v1") && supports("openai-chat-completions-v1", "create")) {
    const chatModels = destinations.filter((destination) => destination.kind === "model" &&
      destination.profile_ids.includes("openai-chat-completions-v1"))
      .map((destination) => projected ? destination.id : destination.model ?? destination.id);
    result.push({ method: "post", path: "/chat/completions", summary: t("chat"),
       body: jsonBody({ model: { ...model, enum: chatModels }, messages: { type: "array", minItems: 1, description: t("conversation"), items: { type: "object", properties: { role: { type: "string", enum: ["system", "developer", "user", "assistant", "tool"], description: t("sender") }, content: { type: "string", minLength: 1, description: t("text") } }, required: ["role", "content"] } }, stream: { type: "boolean", default: false, description: t("stream") }, temperature: { type: "number", minimum: 0, maximum: 2, description: t("temp") }, top_p: { type: "number", minimum: 0, maximum: 1, description: t("topP") }, max_completion_tokens: { type: "integer", minimum: 1, description: t("maxCompletion") } }, ["model", "messages"],
         { model: chatModels[0] ?? "select-a-model", messages: [{ role: "user", content: "Say hello briefly." }], stream: false }) });
  }
   if (!projected && !exactChat && ((profiles.has("openai-responses-v1") && supports("openai-responses-v1", "create")) ||
     (profiles.has("openai-codex-responses-v1") && supports("openai-codex-responses-v1", "create")))) {
    const codex = profiles.has("openai-codex-responses-v1");
    result.push({ method: "post", path: "/responses", summary: codex ? t("codex") : t("response"),
       description: codex ? "Set both credentials in Authentication above the operations:\n\n| Header | Value |\n| --- | --- |\n| `Authorization-Neurwerk` | `Bearer <Neurwerk API key or eligible Keycloak access token>` |\n| `Authorization` | `Bearer <Codex access token>` — not an OpenAI API key |" : undefined,
       parameters: codex ? [{ name: "chatgpt-account-id", in: "header", required: false, schema: { type: "string" }, description: t("account") }] : undefined,
       body: jsonBody({ model, input: { description: t("prompt"), oneOf: [{ type: "string", minLength: 1 }, { type: "array", minItems: 1, items: { type: "object" } }] }, instructions: { type: "string", description: t("instructions") }, stream: { type: "boolean", default: codex, description: t("stream") }, store: { type: "boolean", description: t("store") }, max_output_tokens: { type: "integer", minimum: 1, description: t("maxOut") } }, ["model", "input"],
        { model: sampleModel, input: "Say hello briefly.", stream: codex, ...(codex ? { store: false } : {}) }) });
  }
   if (!projected && !exactChat && profiles.has("anthropic-messages-v1") && supports("anthropic-messages-v1", "create")) {
    result.push({ method: "post", path: "/messages", summary: t("message"),
       parameters: [{ name: "anthropic-version", in: "header", required: true, schema: { type: "string", default: "2023-06-01" }, description: t("version") }],
       body: jsonBody({ model, max_tokens: { type: "integer", minimum: 1, description: t("maxTokens") }, messages: { type: "array", minItems: 1, description: t("turns"), items: { type: "object", properties: { role: { type: "string", enum: ["user", "assistant"], description: t("sender") }, content: { type: "string", description: t("text") } }, required: ["role", "content"] } } }, ["model", "max_tokens", "messages"],
        { model: sampleModel, max_tokens: 128, messages: [{ role: "user", content: "Say hello briefly." }] }) });
  }
  return result;
}

function endpointReference(view: GatewayView, t: Translate) {
  const paths: Record<string, Record<string, unknown>> = {};
  const sockets = new Map<string, { url: string; authentication: string; limitations: string[] }>();
  const selfHostedModels = new Map(view.catalog["self-hosted-api-providers"].flatMap((entry) =>
    entry.destinations.filter((destination) => destination.kind === "model")
      .map((destination) => [destination.id, destination] as const)));
  const selfHostedApi = view.catalog["self-hosted-api-providers"]
    .find((entry) => entry.id === "self-hosted")?.routes
    .find((route) => route.id === "api-self-hosted");
  const tags = groups.map(([, name]) => ({ name: t(name) }));
  const securitySchemes: Record<string, object> = {
    NeurwerkKey: {
      type: "http", scheme: "bearer",
      "x-studio-label": t("bearer"),
      description: t("authHelp"),
    },
    NeurwerkOverrideKey: {
      type: "apiKey", in: "header", name: "Authorization-Neurwerk",
      "x-studio-label": t("override"),
      description: t("overrideAuth"),
    },
  };
  let providerIndex = 0;
  for (const [group, title] of groups) {
    for (const entry of view.catalog[group]) {
      for (const route of entry.routes.filter((item) => item.entry_mode === "api" && item.caller_auth_modes.includes("neurwerk_bearer"))) {
        const tag = t(title);
        if (!URL.canParse(route.url)) continue;
        const url = new URL(route.url);
        const basePath = url.pathname.replace(/\/$/, "");
        const projection = route.projection_destination_ids;
        const destinations = projection
          ? projection.map((id) => selfHostedModels.get(id)).filter((destination) => destination !== undefined)
          : entry.destinations.filter((destination) => destination.endpoint_ids.includes(route.id) &&
            destination.credential_modes.some((mode) => mode.source === route.provider_credential_source));
        if (!destinations.length || (route.provider_credential_source === "global" && entry.global_credential_status !== "configured")) continue;
        if (group === "self-hosted-api-providers" && isAggregateChatOperation(route, selfHostedApi, destinations)) continue;
        const identityScheme = route.identity_header === "Authorization-Neurwerk" ? "NeurwerkOverrideKey" : "NeurwerkKey";
        const profileIds = new Set(destinations.flatMap((destination) => destination.profile_ids));
        const proxyRoute = entry.routes.find((item) => item.entry_mode === "forward_proxy" &&
          URL.canParse(item.url) && new URL(item.url).protocol === "https:" &&
          item.caller_auth_modes.includes("proxy_basic") && destinations.some((destination) => destination.endpoint_ids.includes(item.id)));
        const limitations = view.catalog.profiles.filter((profile) => profileIds.has(profile.id)).flatMap((profile) => profile.limitations);
        const native = group === "self-hosted-api-providers" && projection === undefined
          ? destinations.map((destination) => nativeOperations(basePath, destination, view.catalog.profiles, t))
            .filter((item) => item !== null)
          : [];
        if (native.some((item) => item.websocket)) {
          // WebSocket upgrades use a client-supplied bearer header and cannot be sent by the HTTP console.
          const socketUrl = new URL(url);
          socketUrl.protocol = url.protocol === "https:" ? "wss:" : "ws:";
          sockets.set(socketUrl.href, {
            url: socketUrl.href,
            authentication: `${route.identity_header}: Bearer <${route.caller_auth_modes.includes("oidc_bearer")
              ? "eligible Neurwerk API key or Keycloak access token" : "designated managed Neurwerk API key"}>`,
            limitations: view.catalog.profiles.find((profile) => profile.id === diarizationProfile)?.limitations ?? [],
          });
        }
        const hasOverride = route.provider_credential_source === "override";
        const providerHeader = profileIds.has("anthropic-messages-v1") ? "x-api-key" :
          ["openai-chat-completions-v1", "openai-responses-v1", "openai-codex-responses-v1"].some((profile) => profileIds.has(profile)) ? "Authorization" : null;
        const credentialName = profileIds.has("openai-codex-responses-v1") ? "CodexSubscriptionSession" :
          `${entry.display_name.replace(/[^a-zA-Z0-9]/g, "") || "Provider"}ProviderKey`;
        const providerScheme = hasOverride && providerHeader ? `${credentialName}_${String(providerIndex++)}` : null;
        if (providerScheme && providerHeader) {
          const codex = profileIds.has("openai-codex-responses-v1");
          const keyPage = providerKeyPages[entry.provider_id ?? ""];
          const providerName = entry.display_name.replace(/ sample$/i, "").replace(/ API$/i, "");
          securitySchemes[providerScheme] = {
            ...(providerHeader === "Authorization" ? { type: "http", scheme: "bearer" } :
              { type: "apiKey", in: "header", name: providerHeader }),
            "x-studio-label": codex ? t("codexToken") :
              t("providerKey", { provider: providerName }),
            description: codex
              ? t("codexAuth")
              : t("overrideHelp", { link: keyPage ? t("createKey", { url: keyPage }) : "" }),
          };
        }
        const exactChat = basePath.endsWith("/chat/completions");
        const routeOperations = native.length ? native.flatMap((item) => item.http)
          : operations(t, destinations, view.catalog.profiles, projection !== undefined, exactChat);
        for (const operation of routeOperations) {
          const path = (operation.path === "/responses" && basePath.endsWith("/responses")) ||
            (operation.path === "/chat/completions" && exactChat) ? basePath : `${basePath}${operation.path}`;
          const parameters = [...(operation.parameters ?? []), ...(operation.path === "/models/{model}" ? [{ name: "model", in: "path", required: true, schema: { type: "string", enum: projection ?? destinations.filter((destination) => destination.kind === "model").map((destination) => destination.model ?? destination.id) } }] : [])];
          paths[path] ??= {};
          paths[path][operation.method] = {
            tags: [tag], summary: `${entry.display_name} · ${route.provider_credential_source} · ${operation.summary}`,
            description: [t("identity", { header: route.identity_header, source: route.provider_credential_source }), operation.description,
              proxyRoute && profileIds.has("openai-codex-responses-v1") && operation.path === "/responses"
                ? t("altProxy", { url: proxyRoute.url }) : undefined,
              providerScheme && operation.method === "post" && !profileIds.has("openai-codex-responses-v1")
                ? t("providerRequired") : undefined,
               ...(group === "mcp-servers" ? [] : limitations)].filter(Boolean).join("\n\n"),
            operationId: `${entry.id}-${operation.method}-${path}`,
            servers: [{ url: url.origin }], parameters,
            security: [{ [identityScheme]: [], ...(providerScheme && operation.method === "post" ? { [providerScheme]: [] } : {}) }],
            ...(operation.body ? { requestBody: operation.body } : {}),
            responses: {
              "200": { description: operation.successDescription ?? t("success") },
              "401": { description: t("authRejected") },
              "403": { description: t("denied") },
            },
          };
        }
      }
    }
  }
  const spec = {
    openapi: "3.0.3",
    info: { title: t("title"), version: "1" },
    tags, paths,
    components: { securitySchemes },
    security: [{ NeurwerkKey: [] }],
  };
  return { spec, sockets: [...sockets.values()] };
}

export function GatewayDashboard() {
  const session = useVerifiedSession();
  return <GatewayContent key={`${session.subject}:${session.agentgateway_roles.join(",")}`} subject={session.subject} />;
}

function GatewayReference({ spec }: { spec: ReturnType<typeof endpointReference>["spec"] }) {
  const t = useTranslations("endpoints");
  const container = useRef<HTMLDivElement>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    type RapiDocElement = HTMLElement & { loadSpec: (value: typeof spec) => Promise<void>; requestUpdate: () => void; updateComplete: Promise<boolean> };
    let doc: RapiDocElement | null = null;
    void import("rapidoc").then(() => {
      if (cancelled || !container.current) return;
      doc = document.createElement("rapi-doc") as RapiDocElement;
      for (const [name, value] of Object.entries({
        "render-style": "view", "show-header": "false", "show-info": "false", "show-side-nav": "false",
        "allow-server-selection": "false", "allow-spec-url-load": "false", "allow-spec-file-load": "false",
        "color-scheme": "light", theme: "#5563AB", radius: "lg", "load-fonts": "false",
        "default-schema-tab": "schema", "schema-description-expanded": "false", "persist-auth": "false",
      })) doc.setAttribute(name, value);
      doc.addEventListener("spec-loaded", (event) => {
        if (cancelled || !doc) return;
        const parsed = (event as CustomEvent<{ securitySchemes?: { securitySchemeId: string; type: string; typeDisplay: string; "x-studio-label"?: string }[] }>).detail;
        for (const scheme of parsed.securitySchemes ?? []) {
          if (scheme["x-studio-label"]) scheme.typeDisplay = scheme["x-studio-label"];
        }
        doc.requestUpdate();
        const loaded = doc;
        void loaded.updateComplete.then(() => {
          if (cancelled || !loaded.shadowRoot) return;
          for (const scheme of parsed.securitySchemes ?? []) {
            const input = loaded.shadowRoot.getElementById(`${scheme.type}-${scheme.securitySchemeId}-api-key-input`) as HTMLInputElement | null;
            if (!input) continue;
            if (scheme.securitySchemeId === "NeurwerkOverrideKey") {
              input.placeholder = "Bearer <API key or Keycloak token>";
            } else if (scheme.type === "http" && scheme["x-studio-label"]) {
              input.placeholder = t("bearerAdded", { label: scheme["x-studio-label"].replace(/ \(.*\)$/, "") });
            }
          }
        });
      }, { once: true });
      container.current.appendChild(doc);
      void doc.loadSpec(spec).then(() => {
        if (cancelled || !doc?.shadowRoot) return;
        const style = document.createElement("style");
        style.textContent = `
          :host { height: auto !important; overflow: visible !important; }
          .body, .main-content { height: auto; overflow: visible; }
          .operations-root > #operations-top + div { display: none !important; }
          .operations-root > .section-tag { padding-bottom: 16px; }
          .operations-root > .section-tag + .section-tag { margin-top: 24px; }
          #auth { padding: 20px; border: 1px solid var(--border); border-radius: 12px; }
          #auth-table { border-collapse: separate; border-spacing: 0 10px; }
          #auth-table td { padding: 16px; border: 1px solid var(--border); border-radius: 8px; background: var(--card); }
          #auth-table td > div:has(> code) { display: none; }
          #auth-table td > div[style*="max-height:28px"] { max-height: none !important; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
          #auth-table .api-key-input { flex: 1 1 16rem; min-width: 0; border-radius: 6px; background: var(--background); }
          #auth .m-btn { box-shadow: none; }
        `;
        doc.shadowRoot.appendChild(style);
      }).catch(() => { if (!cancelled) setUnavailable(true); });
    }).catch(() => { if (!cancelled) setUnavailable(true); });
    return () => { cancelled = true; doc?.remove(); };
  }, [spec, t]);

  return <div ref={container} className="endpoint-rapidoc">
    {unavailable && <p role="status" className="text-sm text-muted-foreground">{t("referenceFailed")}</p>}
  </div>;
}

function GatewayContent({ subject }: { subject: string }) {
  const t = useTranslations("endpoints");
  const [view, setView] = useState<GatewayView | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetchGateway(false, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setView(value); })
      .catch(() => { if (!controller.signal.aborted) setView(null); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => { controller.abort(); };
  }, [subject]);

  const reference = useMemo(() => view && endpointReference(view, t), [view, t]);
  const localPreview = view && groups.some(([group]) => view.catalog[group].some((entry) =>
    entry.routes.some((route) => URL.canParse(route.url) && new URL(route.url).hostname === "localhost")));

  if (!reference) return <main className="p-6 text-sm text-muted-foreground" role="status">{loading ? t("loading") : t("unavailable")}</main>;
  const { spec, sockets } = reference;
  const hasHttp = Object.keys(spec.paths).length > 0;
  return <main className="mx-auto max-w-7xl p-4 sm:p-6">
    <h1 className="mb-6 text-2xl font-semibold tracking-tight">{t("title")}</h1>
    {hasHttp && <GatewayReference spec={spec} />}
    {sockets.map((socket) => <section key={socket.url} className="mt-6 space-y-3 rounded-xl border border-border bg-card p-4 text-sm">
      <h2 className="text-lg font-semibold">{t("diarization")}</h2>
      <p className="break-all"><code>{socket.url}</code></p>
      <p>{t("wsHelp")}</p>
      <p className="break-all"><code>{socket.authentication}</code></p>
      <p>{t("wsConnect")}</p>
      <ul className="list-disc space-y-1 pl-5 text-muted-foreground">
        {socket.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}
      </ul>
    </section>)}
    {!hasHttp && !sockets.length && <p className="text-sm text-muted-foreground">{t("noEndpoints")}</p>}
    {localPreview && <section className="mt-6 rounded-xl border border-border bg-card p-4 text-sm text-muted-foreground" aria-label={t("preview")}>
      <h2 className="mb-2 font-semibold text-foreground">{t("preview")}</h2>
      <p>{t("noUpstream")}</p>
      <ul className="mt-2 list-disc space-y-1 pl-5">
        <li>{t("defaultRoutes")} <code>Authorization: Bearer &lt;local Studio Keycloak access token&gt;</code>.</li>
        <li>{t("overrideRoutes")} <code>Authorization-Neurwerk: Bearer &lt;local Studio Keycloak access token&gt;</code>{t("providerHeader")} <code>Authorization</code>.</li>
        <li>{t("keyOverride")} <code>studio-demo-provider-key</code>.</li>
        <li>{t("codexSession")} <code>studio-demo-codex-session</code>.</li>
      </ul>
      <p className="mt-2">{t("noReal")}</p>
    </section>}
  </main>;
}
