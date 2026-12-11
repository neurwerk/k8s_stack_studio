"use client";

import { useTranslations } from "next-intl";
import { Plus, Settings, Globe, Eye } from "lucide-react";

import type { AttachmentMode, AttachmentPolicyVersion, ConfigState, ImageForwarding } from "@/lib/config-generator";
import { isMcpSource, PRESET_ENTITIES, SAFETY_RULES, VALID_ACTIONS } from "@/lib/config-generator";

import { EntityRow } from "./config-panel/entity-row";
import { ModelSourceRules } from "./config-panel/model-source-rules";
import { SafetyRuleRow } from "./config-panel/safety-rule-row";

function Section({ title, children }: { title: string; children?: React.ReactNode }) {
  return <section className="space-y-2"><h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground"><Settings className="h-3.5 w-3.5" />{title}</h2>{children}</section>;
}

export function ConfigPanel({ state, onChange }: { state: ConfigState; onChange: (state: ConfigState) => void }) {
  const t = useTranslations("policy");
  const engine = state.piiEngine;
  const updateEngine = (updates: Partial<ConfigState["piiEngine"]>) => onChange({ ...state, piiEngine: { ...engine, ...updates } });
  const updatePii = (updates: Partial<ConfigState["piiEngine"]["pii"]>) => updateEngine({ pii: { ...engine.pii, ...updates } });
  const updateGateway = (updates: Partial<ConfigState["llmPolicyEngine"]>) => onChange({ ...state, llmPolicyEngine: { ...state.llmPolicyEngine, ...updates } });
  const updateAttachment = (updates: Partial<ConfigState["llmPolicyEngine"]["attachment"]>) => updateGateway({ attachment: { ...state.llmPolicyEngine.attachment, ...updates } });
  const setAttachmentVersion = (version: AttachmentPolicyVersion) => {
    const attachment = { ...state.llmPolicyEngine.attachment };
    if (version === 1) {
      if (attachment.mode === "process") attachment.mode = "extract";
      attachment.imageForwarding = "none";
      attachment.faceProtectionEnabled = false;
      attachment.supportsImages = false;
    } else if (version === 2) {
      if (attachment.imageForwarding === "if-policy-allows") attachment.imageForwarding = "none";
      attachment.supportsImages = false;
    }
    onChange({ ...state, llmPolicyEngine: { ...state.llmPolicyEngine, attachmentPolicyVersion: version, attachment } });
  };
  const setAttachmentMode = (mode: AttachmentMode) => {
    if (mode === "passthrough") {
      updateAttachment({ mode, piiMode: "disabled", imageForwarding: "none", faceProtectionEnabled: false, supportsImages: false });
    } else if (mode === "block") {
      updateAttachment({ mode, imageForwarding: "none", faceProtectionEnabled: false, supportsImages: false });
    } else {
      updateAttachment({ mode, faceProtectionEnabled: state.llmPolicyEngine.attachmentPolicyVersion > 1 });
    }
  };
  const setImageForwarding = (imageForwarding: ImageForwarding) => {
    if (imageForwarding === "if-no-pii-detected" || imageForwarding === "if-policy-allows") {
      updateAttachment({ imageForwarding, piiMode: attachment.piiMode === "disabled" ? "enforce" : attachment.piiMode, faceProtectionEnabled: true });
    } else if (imageForwarding === "pii-unchecked") {
      updateAttachment({
        imageForwarding,
        faceProtectionEnabled: false,
        supportsImages: state.llmPolicyEngine.attachmentPolicyVersion === 3,
      });
    } else updateAttachment({ imageForwarding });
  };
  const usedTypes = new Set(engine.pii.entityPolicies.map((entry) => entry.entityType));
  const presets = PRESET_ENTITIES.filter((entity) => !usedTypes.has(entity));
  const attachment = state.llmPolicyEngine.attachment;
  const attachmentVersion = state.llmPolicyEngine.attachmentPolicyVersion;
  const processingAttachments = attachment.mode === "process" || attachment.mode === "extract";
  const fallback = engine.pii.entityPolicies.find((entry) => entry.entityType === "MCP_TOOL_DEFAULT") ?? { entityType: "MCP_TOOL_DEFAULT", action: "block", params: {}, patterns: [] };

  return <div className="policy-config space-y-5">
    <Section title={t("engine")}>
      <div className="flex flex-wrap items-center gap-2 text-[10px]"><Globe className="h-3.5 w-3.5" /><label>{t("languages")}</label><select multiple value={engine.pii.analyzerLanguages} onChange={(event) => updatePii({ analyzerLanguages: Array.from(event.target.selectedOptions, (option) => option.value) })}><option value="en">{t("english")}</option><option value="de">{t("german")}</option><option value="nl">{t("dutch")}</option></select><span>{t("defaultAction")}</span><select value={engine.pii.defaultAction} onChange={(event) => updatePii({ defaultAction: event.target.value })}>{VALID_ACTIONS.filter((action) => action !== "reversible_replace").map((action) => <option key={action}>{action}</option>)}</select></div>
      <label className="flex items-center gap-2 text-[10px] text-muted-foreground"><input type="checkbox" checked={engine.pii.maskOnReroute} onChange={(event) => updatePii({ maskOnReroute: event.target.checked })} />{t("mask")}</label>
      <label className="block text-[10px] text-muted-foreground">{t("threshold", { value: engine.pii.scoreThreshold.toFixed(2) })}<input className="block w-full" type="range" min="0" max="1" step="0.01" value={engine.pii.scoreThreshold} onChange={(event) => updatePii({ scoreThreshold: Number(event.target.value) })} /></label>
    </Section>

    <Section title={t("attachments")}>
      <div className="grid gap-2 rounded border border-border bg-muted/20 p-2 text-[11px] sm:grid-cols-2">
        <label className="space-y-1">{t("version")}<select className="block w-full" value={attachmentVersion} onChange={(event) => setAttachmentVersion(Number(event.target.value) as AttachmentPolicyVersion)}><option value="1">{t("docs")}</option><option value="2">{t("images")}</option><option value="3">{t("faces")}</option></select></label>
        <label className="space-y-1">{t("documentHandling")}<select className="block w-full" value={attachment.mode} onChange={(event) => setAttachmentMode(event.target.value as AttachmentMode)}><option value="block">{t("blockAttachments")}</option>{attachmentVersion > 1 && <option value="process">{t("processAttachments")}</option>}<option value="extract">{t("extract")}</option><option value="passthrough">{t("passAttachments")}</option></select></label>
        <label className="space-y-1">{t("analyze")}<select className="block w-full" value={attachment.piiMode} disabled={attachment.mode === "passthrough"} onChange={(event) => {
          const piiMode = event.target.value;
          if (piiMode === "enforce" || piiMode === "observe" || piiMode === "disabled") {
            updateAttachment({ piiMode, imageForwarding: piiMode === "disabled" && ["if-no-pii-detected", "if-policy-allows"].includes(attachment.imageForwarding) ? "none" : attachment.imageForwarding });
          }
        }}><option value="enforce">{t("enforceText")}</option><option value="observe">{t("observeText")}</option><option value="disabled">{t("disableText")}</option></select></label>
        {attachmentVersion > 1 && processingAttachments && <label className="flex items-center gap-2"><input type="checkbox" checked={attachment.faceProtectionEnabled} onChange={(event) => updateAttachment({ faceProtectionEnabled: event.target.checked, imageForwarding: !event.target.checked && ["if-no-pii-detected", "if-policy-allows"].includes(attachment.imageForwarding) ? "none" : attachment.imageForwarding })} />{t("protect")}</label>}
        {attachmentVersion > 1 && processingAttachments && <label className="space-y-1">{t("forward")}<select className="block w-full" value={attachment.imageForwarding} onChange={(event) => setImageForwarding(event.target.value as ImageForwarding)}><option value="none">{t("textOnly")}</option><option value="if-no-pii-detected">{t("noPii")}</option>{attachmentVersion === 3 && <option value="if-policy-allows">{t("ifAllowed")}</option>}<option value="pii-unchecked">{t("unchecked")}</option></select></label>}
        {attachmentVersion === 3 && processingAttachments && <label className="flex items-center gap-2"><input type="checkbox" checked={attachment.supportsImages} onChange={(event) => updateAttachment({ supportsImages: event.target.checked })} />{t("supportsImages")}</label>}
      </div>
      {attachment.mode === "passthrough" && <p className="text-[10px] text-amber-600">{t("raw")}</p>}
      {attachment.imageForwarding === "pii-unchecked" && <p className="text-[10px] text-amber-600">{t("uncheckedHelp")}</p>}
      {attachmentVersion === 3 && <div className="grid gap-2 rounded border border-border p-2 text-[11px] sm:grid-cols-2"><label className="space-y-1">{t("faceFound")}<select className="block w-full" value={engine.attachments.faces.action} onChange={(event) => updateEngine({ attachments: { ...engine.attachments, faces: { ...engine.attachments.faces, action: event.target.value as ConfigState["piiEngine"]["attachments"]["faces"]["action"] } } })}><option value="block">{t("block")}</option><option value="text-only">{t("sendText")}</option><option value="reroute">{t("reroute")}</option></select></label>{engine.attachments.faces.action === "reroute" && <label className="space-y-1">{t("route")}<input className="block w-full" value={engine.attachments.faces.routeClass} onChange={(event) => updateEngine({ attachments: { ...engine.attachments, faces: { ...engine.attachments.faces, routeClass: event.target.value } } })} placeholder={engine.routing.defaultTarget} /></label>}</div>}
      <p className="text-[10px] text-muted-foreground">{t("attachmentHelp")}</p>
    </Section>

    <Section title={t("safety")}><div className="space-y-1 rounded border border-border bg-muted/20 p-2">{SAFETY_RULES.map((rule) => <label key={rule.id} className="flex items-center gap-2 text-[11px]"><input type="checkbox" checked={engine.safety.enabled.includes(rule.key)} onChange={(event) => updateEngine({ safety: { ...engine.safety, enabled: event.target.checked ? [...engine.safety.enabled, rule.key] : engine.safety.enabled.filter((key) => key !== rule.key) } })} />{t(rule.id)}</label>)}</div>
      {engine.safety.custom.map((rule, index) => <SafetyRuleRow key={`${rule.name}-${index}`} rule={rule} onChange={(next) => { const custom = [...engine.safety.custom]; custom[index] = next; updateEngine({ safety: { ...engine.safety, custom } }); }} onRemove={() => updateEngine({ safety: { ...engine.safety, custom: engine.safety.custom.filter((_, item) => item !== index) } })} />)}
      <button className="inline-flex items-center gap-1 rounded border border-dashed px-2 py-1 text-[10px]" onClick={() => updateEngine({ safety: { ...engine.safety, custom: [...engine.safety.custom, { name: "customRule", pattern: "", action: "block", message: "Blocked by custom rule" }] } })}><Plus className="h-3 w-3" />{t("customRule")}</button>
    </Section>

    <Section title={t("sourceRules")}>
      <p className="text-[11px] text-muted-foreground">{t("sourceHelp")}</p>
      <EntityRow entry={fallback} fixedName sourceRule defaultTarget={engine.routing.defaultTarget} onChange={(next) => updatePii({ entityPolicies: [...engine.pii.entityPolicies.filter((entry) => entry.entityType !== "MCP_TOOL_DEFAULT"), next] })} />
      {engine.pii.entityPolicies.map((entry, index) => isMcpSource(entry.entityType) && entry.entityType !== "MCP_TOOL_DEFAULT" ? <EntityRow key={index} entry={entry} sourceRule defaultTarget={engine.routing.defaultTarget} usedNames={engine.pii.entityPolicies.filter((_, item) => item !== index).map((item) => item.entityType)} onChange={(next) => { const policies = [...engine.pii.entityPolicies]; policies[index] = next; updatePii({ entityPolicies: policies }); }} onRemove={() => updatePii({ entityPolicies: engine.pii.entityPolicies.filter((_, item) => item !== index) })} /> : null)}
      <button className="btn btn-outline btn-xs" onClick={() => { let name = "MCP_TOOL_NEW_SOURCE"; let suffix = 2; while (usedTypes.has(name)) name = `MCP_TOOL_NEW_SOURCE_${suffix++}`; updatePii({ entityPolicies: [...engine.pii.entityPolicies, { entityType: name, action: "block", params: {}, patterns: [] }] }); }}><Plus className="h-3 w-3" />{t("addSource")}</button>
    </Section>

    <Section title={t("modelOverrides")}><ModelSourceRules policies={engine.pii.modelSourcePolicies} defaultTarget={engine.routing.defaultTarget} onChange={(modelSourcePolicies) => updatePii({ modelSourcePolicies })} /></Section>

    <Section title={t("entityPolicies")}><div className="space-y-2">{engine.pii.entityPolicies.map((entry, index) => !isMcpSource(entry.entityType) ? <EntityRow key={`${entry.entityType}-${index}`} entry={entry} onChange={(next) => { const policies = [...engine.pii.entityPolicies]; policies[index] = next; updatePii({ entityPolicies: policies }); }} onRemove={() => updatePii({ entityPolicies: engine.pii.entityPolicies.filter((_, item) => item !== index) })} /> : null)}</div>
      <div className="flex gap-2"><button className="inline-flex items-center gap-1 rounded border border-dashed px-2 py-1 text-[10px]" onClick={() => updatePii({ entityPolicies: [...engine.pii.entityPolicies, { entityType: "NEW_ENTITY", action: "replace", params: {}, patterns: [] }] })}><Plus className="h-3 w-3" />{t("customEntity")}</button><select value="" onChange={(event) => { if (event.target.value) updatePii({ entityPolicies: [...engine.pii.entityPolicies, { entityType: event.target.value, action: "replace", params: {}, patterns: [] }] }); }}><option value="">{t("preset")}</option>{presets.map((entity) => <option key={entity}>{entity}</option>)}</select></div>
    </Section>

    <Section title={t("classifier")}><div className="flex items-center gap-2 text-[10px]"><Eye className="h-3.5 w-3.5" /><input value={engine.classifier.defaultClass} onChange={(event) => updateEngine({ classifier: { ...engine.classifier, defaultClass: event.target.value } })} /></div></Section>
    <Section title={t("generatedConnection")}><p className="text-[10px] text-muted-foreground">{t("owners")}</p></Section>
  </div>;
}
