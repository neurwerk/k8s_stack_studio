/** PII Actions reference — collapsible table from the shared PII Engine registry. */

"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import { BookOpen, ChevronDown } from "lucide-react";
import type { ActionDef } from "@/lib/api/policy-engine";
import { getActions } from "@/lib/api/policy-engine";
import { FALLBACK_ACTIONS } from "@/lib/actions-fallback";

const SEVERITY_STYLES: Record<ActionDef["severity"], string> = {
  pass: "badge-success badge-outline",
  fail: "badge-error badge-outline",
  info: "badge-info badge-outline",
  warn: "badge-warning badge-outline",
};

function Badge({ label, severity }: { label: string; severity: ActionDef["severity"] }) {
  return (
    <span className={`badge badge-sm font-medium ${SEVERITY_STYLES[severity]}`}>
      {label}
    </span>
  );
}

export function ActionsReference() {
  const t = useTranslations("actions");
  const notes = useTranslations("actionNotes");
  const [actions, setActions] = useState<ActionDef[] | null>(null);
  const [show, setShow] = useState(false);
  const [fromLive, setFromLive] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getActions()
      .then((res) => {
        if (cancelled || res.length === 0) return;
        setActions(res);
        setFromLive(true);
      })
      .catch(() => {
        if (!cancelled) setActions(FALLBACK_ACTIONS);
      });
    return () => { cancelled = true; };
  }, []);

  const items = actions ?? FALLBACK_ACTIONS;

  return (
    <div className="card overflow-hidden border border-border bg-card">
      <button
        onClick={() => { setShow(!show); }}
        className="w-full flex items-center justify-between px-4 py-3 text-sm font-medium text-foreground hover:bg-muted transition-colors"
      >
        <span className="flex items-center gap-2">
          <BookOpen className="h-4 w-4 text-muted-foreground" />
          {t("title")}
          <span className="text-[9px] text-muted-foreground/60 font-normal">
            {fromLive ? t("live") : t("offline")}
          </span>
        </span>
        <ChevronDown
          className={`h-4 w-4 text-muted-foreground transition-transform duration-200 ${
            show ? "rotate-180" : ""
          }`}
        />
      </button>
      <div
        className={`transition-all duration-300 ease-in-out overflow-y-auto ${
          show ? "max-h-[700px] opacity-100" : "max-h-0 opacity-0"
        }`}
      >
        <div className="px-4 pb-4 border-t border-border">
          <div className="pt-3 space-y-3">
            {items.map((a) => {
              const fallback = FALLBACK_ACTIONS.find((entry) => entry.name === a.name);
              return (
              <div key={a.name} className="rounded border border-border bg-background p-2.5 space-y-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-[11px] font-mono font-semibold">{a.name}</span>
                  <Badge label={t("decision", { value: a.decision })} severity={a.severity} />
                  <Badge label={t("strictness", { value: a.strictness })} severity={a.severity} />
                  <Badge label={a.reversible ? t("reversible") : t("irreversible")} severity={a.reversible ? "pass" : "info"} />
                  {a.params.length === 0 && (
                    <span className="text-[9px] text-muted-foreground/60">{t("noParams")}</span>
                  )}
                </div>
                {a.params.length > 0 && (
                  <div className="text-[9px] font-mono text-muted-foreground flex flex-wrap gap-x-3 gap-y-0.5">
                    {a.params.map((p) => (
                      <span key={p.name}>
                        {p.name}: {p.default || t("required")}
                        {p.description ? ` — ${p.description === fallback?.params.find((param) => param.name === p.name)?.description && notes.has(p.name) ? notes(p.name) : p.description}` : ""}
                      </span>
                    ))}
                  </div>
                )}
                <div className="text-[9px]">
                  <span className="text-muted-foreground/60">{t("in")}</span>
                   <span className="font-mono">{a.exampleInput ?? t("value")}</span>
                  <span className="text-muted-foreground/60 ml-2">{t("out")}</span>
                   <span className="font-mono">{a.exampleOutput ?? t("result")}</span>
                </div>
                {a.notes && (
                  <p className="text-[9px] text-muted-foreground/70">{a.notes === fallback?.notes && notes.has(a.name) ? notes(a.name) : a.notes}</p>
                )}
              </div>
            ); })}
          </div>
        </div>
      </div>
    </div>
  );
}
