"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api/client";

type Publication = "published" | "pending-discovery" | "error" | "unavailable";
type Check = "passed" | "failed" | "unavailable";
type Connection = "connected" | "connect required" | "status unavailable";
interface Scenario {
  id: "context7" | "brave" | "github";
  publication: Publication;
  check: Check;
}
interface PreviewState { integrations: Scenario[]; connection: Connection }

export function McpPreview() {
  const t = useTranslations("mcpPreview");
  const [state, setState] = useState<PreviewState | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    apiGet<PreviewState>("/dev/mcp/scenarios")
      .then((value) => { setState(value); })
      .catch(() => { setError("signin"); });
  }, []);
  async function apply(body: { integration: Scenario["id"]; publication: Publication; check: Check; connection: Connection }) {
    setBusy(true);
    setError("");
    try {
      await apiPost<typeof body, PreviewState>("/dev/mcp/scenario", body);
      window.location.reload();
    } catch {
      setError("failedUpdate");
      setBusy(false);
    }
  }
  async function publish() {
    setBusy(true);
    try {
      await apiPost<Record<string, never>, PreviewState>("/dev/mcp/publish", {});
      window.location.reload();
    } catch {
      setError("discover");
      setBusy(false);
    }
  }
  return (
    <details className="rounded-lg border border-error/25 bg-error/5 p-4">
      <summary className="cursor-pointer text-sm font-medium">{t("title")}</summary>
      <p className="mt-2 text-xs text-muted-foreground">{t("intro")}</p>
      {state?.integrations.map((item) => (
        <div key={item.id} className="mt-3 flex flex-wrap items-center gap-3 text-sm">
          <strong className="min-w-20">{item.id}</strong>
          <span className="text-xs text-muted-foreground">{item.id === "github" ? t("individual") : t("shared")}</span>
          <label>{t("tools")} <select aria-label={t("publicationLabel", { id: item.id })} className="select select-sm ml-1" value={item.publication}
            disabled={busy} onChange={(event) => void apply({ integration: item.id, publication: event.target.value as Publication, check: item.check, connection: state.connection })}>
            <option value="published">{t("pub")}</option><option value="pending-discovery">{t("pending")}</option>
            <option value="error">{t("error")}</option><option value="unavailable">{t("na")}</option>
          </select></label>
          <label>{t("check")} <select aria-label={t("checkLabel", { id: item.id })} className="select select-sm ml-1" value={item.check}
            disabled={busy} onChange={(event) => void apply({ integration: item.id, publication: item.publication, check: event.target.value as Check, connection: state.connection })}>
            <option value="passed">{t("passed")}</option><option value="failed">{t("failed")}</option><option value="unavailable">{t("na")}</option>
          </select></label>
          {item.id === "github" && <label>{t("connection")} <select aria-label={t("sample")} className="select select-sm ml-1"
            value={state.connection} disabled={busy} onChange={(event) => void apply({ integration: item.id, publication: item.publication,
              check: item.check, connection: event.target.value as Connection })}>
            <option value="connected">{t("connected")}</option><option value="connect required">{t("disconnected")}</option>
            <option value="status unavailable">{t("na")}</option>
          </select></label>}
        </div>
      ))}
      {state?.integrations.find((item) => item.id === "github")?.publication === "pending-discovery" &&
        <button type="button" className="btn btn-sm btn-outline mt-3" disabled={busy} onClick={() => void publish()}>
          {t("simulate")}
        </button>}
      {error && <p role="alert" className="mt-3 text-xs text-error">{t(error)}</p>}
    </details>
  );
}
