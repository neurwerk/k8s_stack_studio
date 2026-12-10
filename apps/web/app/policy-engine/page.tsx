/** @file PII Policy page - config panel, YAML preview, and model-free evaluation. */

"use client";

import { useTranslations } from "next-intl";
import { useRef, useState } from "react";
import { Shield, Settings2, ChevronDown, MessageSquare, Play, Loader2, XCircle } from "lucide-react";
import { PolicyTester, TEST_TEMPLATES, getTemplateGroups, buildRequest } from "@/components/policy-tester";
import { ConfigPanel } from "@/components/config-panel";
import { ConfigPreview } from "@/components/config-preview";
import { ActionsReference } from "@/components/actions-reference";
import type { ConfigState } from "@/lib/config-generator";
import { createDefaultState, toPolicyOverride } from "@/lib/config-generator";
import type { EvaluateResponse } from "@/lib/api/policy-engine";
import { policyEngineEvaluate } from "@/lib/api/policy-engine";
import { useIsPiiAdmin } from "@/lib/auth/roles";

const DEFAULT_TEXT =
  "Hello John Doe, my AWS key is AKIAIOSFODNN7EXAMPLE and my email is john@example.com";

export default function PolicyEnginePage() {
  const t = useTranslations("policy");
  const example = useTranslations("policyExamples");
  const isPiiAdmin = useIsPiiAdmin();
  const [config, setConfig] = useState<ConfigState>(createDefaultState);
  const [showConfig, setShowConfig] = useState(false);
  const [useDraftPolicy, setUseDraftPolicy] = useState(false);
  const [testText, setTestText] = useState(DEFAULT_TEXT);
  const [mcpSourceText, setMcpSourceText] = useState("");
  const [destinationModel, setDestinationModel] = useState("");
  const validModel = !destinationModel || /^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$/.test(destinationModel);
  const mcpSources = mcpSourceText.trim() ? mcpSourceText.trim().split(/[\s,]+/) : [];
  const validSources = mcpSources.length <= 32 && mcpSources.every((source) => source.length <= 64 && /^MCP_TOOL_[A-Z0-9_]+$/.test(source));
  const [template, setTemplate] = useState("");

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<EvaluateResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const evaluationId = useRef(0);

  if (!isPiiAdmin) {
    return <div className="mx-auto max-w-3xl px-8 py-12 text-sm text-muted-foreground">{t("access")}</div>;
  }

  const clearEvaluation = () => {
    evaluationId.current += 1;
    setResult(null);
    setError(null);
    setLoading(false);
  };

  const updateTestText = (value: string) => {
    setTestText(value);
    clearEvaluation();
  };

  const handleEvaluate = async () => {
    if (!testText.trim() || !validSources || !validModel) return;
    const requestId = ++evaluationId.current;
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const req = buildRequest(testText);
      const policy = useDraftPolicy ? toPolicyOverride(config.piiEngine) : undefined;
      const res = await policyEngineEvaluate(req, policy, mcpSources, destinationModel || undefined);
      if (requestId === evaluationId.current) setResult(res);
    } catch {
      if (requestId === evaluationId.current) {
        setError(t("error"));
      }
    } finally {
      if (requestId === evaluationId.current) setLoading(false);
    }
  };

  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-8">
      {/* ── Header ─────────────────────────────────────────────────────── */}
      <div className="mb-8">
        <div className="flex items-center gap-3">
          <Shield className="h-6 w-6 text-sidebar-primary" />
          <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
        </div>
        <p className="mt-2 text-sm text-muted-foreground">
          {t("intro")}
        </p>
      </div>

      <div className="space-y-6">
        {/* ── Config Accordion ─────────────────────────────────────────── */}
        <div className="card overflow-hidden border border-border bg-card">
          <div className="flex items-center">
            <button
              onClick={() => { setShowConfig(!showConfig); }}
              className="flex-1 flex items-center justify-between px-4 py-3 text-sm font-medium text-foreground hover:bg-muted transition-colors"
            >
              <span className="flex items-center gap-2">
                <Settings2 className="h-4 w-4 text-muted-foreground" />
                {t("configure")}
              </span>
              <ChevronDown
                className={`h-4 w-4 text-muted-foreground transition-transform duration-200 ${
                  showConfig ? "rotate-180" : ""
                }`}
              />
            </button>
          </div>
          <div
            className={`transition-all duration-300 ease-in-out overflow-y-auto ${
              showConfig ? "max-h-[600px] opacity-100" : "max-h-0 opacity-0"
            }`}
          >
            <div className="px-4 pb-4 border-t border-border">
              <div className="pt-4">
                <ConfigPanel
                  state={config}
                  onChange={(nextConfig) => {
                    setConfig(nextConfig);
                    clearEvaluation();
                  }}
                />
              </div>
            </div>
          </div>
        </div>

        {/* ── PII Actions Reference ───────────────────────────────────── */}
        <ActionsReference />

        {/* ── YAML Preview ─────────────────────────────────────────────── */}
        <ConfigPreview state={config} />

        {/* ── User input ─────────────────────────────────────────────────── */}
        <div className="card overflow-hidden border border-border bg-card">
          <div className="flex items-center gap-2 px-3 py-1.5 bg-muted/20 border-b border-border">
            <MessageSquare className="h-3.5 w-3.5 text-muted-foreground" />
            <span className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wider">
              {t("userInput")}
            </span>
          </div>
          <div className="px-4 py-3 space-y-3">
            <div className="flex items-center gap-2">
              <label htmlFor="policy-test-text" className="text-sm font-medium text-foreground">{t("text")}</label>
              <select
                value={template}
                onChange={(e) => {
                  const val = e.target.value;
                  setTemplate(val);
                  if (val && TEST_TEMPLATES[val]) {
                      updateTestText(TEST_TEMPLATES[val].text);
                  }
                }}
                 className="select select-bordered bg-base-100 text-sm"
              >
                <option value="">{t("examples")}</option>
                {getTemplateGroups().map(({ group, keys }) => (
                  <optgroup key={group} label={example(group)}>
                    {keys.map((key) => (
                      <option key={key} value={key}>
                        {example(key)}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>
            <textarea
              id="policy-test-text"
              value={testText}
              onChange={(e) => {
                  updateTestText(e.target.value);
                setTemplate("");
              }}
              rows={4}
               className="textarea textarea-bordered w-full bg-base-100 font-mono text-sm resize-y"
              placeholder={t("placeholder")}
            />
            <label className="block space-y-1 text-sm" htmlFor="policy-test-model">{t("model")}
              <input id="policy-test-model" list="policy-model-ids" className="input input-bordered w-full font-mono text-sm" value={destinationModel} maxLength={128} aria-invalid={!validModel} onChange={(event) => { setDestinationModel(event.target.value); clearEvaluation(); }} />
              <datalist id="policy-model-ids">{Object.keys(config.piiEngine.pii.modelSourcePolicies).map((id) => <option key={id} value={id} />)}</datalist>
              <span className="block text-xs text-muted-foreground">{t("modelHelp")}</span>
              {!validModel && <span className="block text-xs text-error">{t("modelFormat")}</span>}
            </label>
            <label className="block space-y-1 text-sm" htmlFor="policy-test-sources">{t("sources")}
              <input id="policy-test-sources" className="input input-bordered w-full font-mono text-sm" value={mcpSourceText} aria-invalid={!validSources} onChange={(event) => { setMcpSourceText(event.target.value); clearEvaluation(); }} placeholder="MCP_TOOL_SALESFORCE, MCP_TOOL_BRAVE" />
              <span className="block text-[11px] text-muted-foreground">{t("sourcesHelp")}</span>
              {!validSources && <span className="block text-xs text-error">{t("sourceFormat")}</span>}
            </label>
            {error && (
               <div className="alert alert-error flex items-start gap-2" role="alert">
                 <XCircle className="h-4 w-4 mt-0.5 shrink-0" />
                 <span className="text-sm">{error}</span>
              </div>
            )}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="flex items-center gap-2 text-[11px] text-muted-foreground">
                <input
                  type="checkbox"
                  checked={useDraftPolicy}
                  onChange={(event) => {
                    setUseDraftPolicy(event.target.checked);
                    clearEvaluation();
                  }}
                   className="checkbox checkbox-primary checkbox-sm"
                />
                {t("draft")}
              </label>
              <button
                onClick={() => { void handleEvaluate(); }}
                disabled={loading || !testText.trim() || !validSources || !validModel}
                aria-busy={loading}
                 className="btn btn-primary shrink-0 gap-2"
              >
                {loading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-4 w-4" />
                )}
                {loading ? t("running") : t("evaluate")}
              </button>
            </div>
            {loading && <p className="text-[11px] text-muted-foreground" role="status">{t("runningHelp")}</p>}
          </div>
        </div>

        {/* ── Tester ───────────────────────────────────────────────────── */}
        <PolicyTester request={buildRequest(testText)} result={result} />
      </div>
    </div>
  );
}
