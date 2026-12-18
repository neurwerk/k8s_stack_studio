import { useTranslations } from "next-intl";
import type { GatewayFilters } from "@/lib/api/gateway-metadata";


export function GatewayClassificationFilters({ value, onChange }: {
  value: GatewayFilters; onChange: (value: GatewayFilters) => void;
}) {
  const t = useTranslations("gatewayFilters");
  const selectors = [
    ["identity_source", t("identitySource"), { "keycloak-jwt": "Keycloak JWT", "neurwerk-api-key": t("neurwerkKey"), "github-account": "GitHub" }],
    ["identity_assurance", t("assurance"), { authenticated: t("authenticated"), "provider-attributed": t("attributed") }],
    ["identity_mode", t("identityMode"), { linked: t("linked"), provider: t("providerOnly") }],
    ["credential_kind", t("platform"), { personal: t("personal"), managed: t("managed") }],
    ["billing_classification", t("billing"), {global_api: t("global_api"), override_api: t("override_api"), subscription: t("subscription"), self_hosted: t("self_hosted"), unknown: t("unknown")}],
    ["provider_credential_source", t("provider"), { global: t("global"), override: t("override"), none: t("none") }],
    ["entry_mode", t("entry"), { api: t("api"), forward_proxy: t("forward") }],
    ["destination_kind", t("kind"), { model: t("model"), mcp: t("mcp"), application: t("app") }],
  ] as const;

  const identifiers = [
    ["app_id", t("oidc")], ["credential_id", t("key")],
    ["destination_id", t("destination")], ["provider_id", t("providerId")], ["binding_id", t("binding")],
    ["protocol_profile", t("protocol")], ["operation_id", t("operation")], ["policy_revision", t("policy")],
    ["requested_model", t("requested")], ["resolved_model", t("resolved")], ["request_id", t("request")],
  ] as const;

  return <fieldset className="min-w-0 space-y-3">
    <legend className="mb-2 text-sm font-medium">{t("gateway")}</legend>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {selectors.map(([key, label, options]) => <label key={key} className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
        {label}
        <select aria-label={label} className="select select-bordered w-full bg-base-100 text-sm" value={value[key] ?? ""}
          onChange={(event) => { onChange({ ...value, [key]: event.target.value }); }}>
          <option value="">{t("all")}</option>
          {Object.entries(options).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
      </label>)}
    </div>
    <details>
      <summary className="cursor-pointer text-xs text-muted-foreground">{t("exact")}</summary>
      <div className="mt-2 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {identifiers.map(([key, label]) => <label key={key} className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
          {label}
          <input aria-label={label} className="input input-bordered w-full bg-base-100 text-sm" maxLength={256} value={value[key] ?? ""}
            disabled={key === "request_id" && value.transport === "websocket"}
            onChange={(event) => { onChange({ ...value, [key]: event.target.value }); }} />
        </label>)}
      </div>
    </details>
    <p className="text-xs text-muted-foreground">{t("help")}</p>
  </fieldset>;
}
