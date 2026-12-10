"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import {
  getNoticeOverrides, getNoticePreferences, saveNoticeOverrides, saveNoticePreferences,
} from "@/lib/api/notice-preferences";
import type { NoticeOverrides, NoticePreferences } from "@/lib/api/notice-preferences";

const fields = [
  "show_no_pii",
  "show_pass",
  "show_changes",
  "show_reroutes",
  "show_timing",
  "show_no_faces",
  "show_detected_faces",
  "show_unscanned_faces",
] as const;

export function inheritedNoticeOverrides(): NoticeOverrides {
  return {
    notices_enabled: null,
    ...Object.fromEntries(fields.map((name) => [name, null])),
  } as NoticeOverrides;
}

export function NoticeControls({ values, profile, isKey, onChange }: {
  values: NoticePreferences | NoticeOverrides;
  profile: NoticePreferences | null;
  isKey: boolean;
  onChange: (next: NoticePreferences | NoticeOverrides) => void;
}) {
  const t = useTranslations("notices");
  const masterEnabled = values.notices_enabled ?? profile?.notices_enabled ?? true;

  function switchAll(enabled: boolean) {
    onChange({
      ...values,
      ...Object.fromEntries(fields.map((name) => [name, enabled])),
      notices_enabled: enabled,
    });
  }

  function resetOverrides(name?: keyof NoticePreferences) {
    if (!isKey) return;
    onChange(name ? { ...values, [name]: null } : inheritedNoticeOverrides());
  }

  return <div className="mt-4 space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-primary/20 bg-accent/50 p-3">
      <div>
        <p className="text-sm font-semibold">{t("extra")}</p>
        <p className="text-xs text-muted-foreground">{t("all")}</p>
      </div>
      <div className="flex items-center gap-3">
        {isKey && values.notices_enabled === null && (
          <span className="text-xs text-muted-foreground">{t("inherits")}</span>
        )}
        <span className="text-xs font-medium">{masterEnabled ? t("on") : t("off")}</span>
        <input type="checkbox" className="toggle toggle-primary toggle-sm"
          aria-label={t("master")} checked={masterEnabled}
          onChange={(event) => { switchAll(event.target.checked); }} />
      </div>
    </div>
    {isKey && <button type="button" className="btn btn-ghost btn-xs" onClick={() => { resetOverrides(); }}>
      {t("useProfile")}
    </button>}
    <div className="ml-4 border-l-2 border-border pl-4 sm:ml-6 sm:pl-6">
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{t("categories")}</p>
      <div className="grid gap-x-6 sm:grid-cols-2">
        {fields.map((name) => {
          const label = t(name);
          const enabled = masterEnabled && (values[name] ?? profile?.[name] ?? true);
          return (
            <div key={name} className="flex items-center justify-between gap-3 border-b border-border/70 py-2">
              <div className="min-w-0">
                <p className="text-sm">{label}</p>
                {isKey && values[name] === null && (
                  <p className="text-xs text-muted-foreground">{t("inherits")}</p>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {isKey && values[name] !== null && (
                  <button type="button" className="btn btn-ghost btn-xs" disabled={!masterEnabled}
                    onClick={() => { resetOverrides(name); }}>{t("inherit")}</button>
                )}
                <span className="text-xs font-medium">{enabled ? t("on") : t("off")}</span>
                <input type="checkbox" className="toggle toggle-primary toggle-sm"
                  aria-label={label} checked={enabled} disabled={!masterEnabled}
                  onChange={(event) => { onChange({ ...values, [name]: event.target.checked }); }} />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  </div>;
}

export function NoticeSettings({ keyId, asPage = false }: { keyId?: string; asPage?: boolean }) {
  const t = useTranslations("notices");
  const [values, setValues] = useState<NoticePreferences | NoticeOverrides | null>(null);
  const [profile, setProfile] = useState<NoticePreferences | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<"loadFailed" | "saveFailed" | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let active = true;
    const load = keyId
      ? Promise.all([getNoticeOverrides(keyId), getNoticePreferences()]).then(([overrides, user]) => {
        if (active) setProfile(user);
        return overrides;
      })
      : getNoticePreferences();
    void load.then((result) => { if (active) setValues(result); })
      .catch(() => { if (active) setError("loadFailed"); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [keyId]);

  async function save() {
    if (!values) return;
    setSaving(true);
    setSaved(false);
    setError(null);
    try {
      if (keyId) await saveNoticeOverrides(keyId, values);
      else await saveNoticePreferences(values as NoticePreferences);
      setSaved(true);
    } catch {
      setError("saveFailed");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="card mt-6 border border-border bg-card p-6">
      {asPage ? <h1 className="text-2xl font-semibold">{t("title")}</h1>
        : <h2 className="text-lg font-semibold">{keyId ? t("keyNotices") : t("title")}</h2>}
      <p className="mt-1 text-sm text-muted-foreground">
        {keyId
          ? t("keyIntro")
          : t("intro")}
      </p>
      {loading && <p role="status" className="mt-3">{t("loading")}</p>}
      {error && <p role="alert" className="mt-3 text-error">{t(error)}</p>}
      {values && <NoticeControls values={values} profile={profile} isKey={Boolean(keyId)}
        onChange={(next) => { setValues(next); setSaved(false); }} />}
      {values && <div className="mt-4 flex flex-wrap items-center justify-end gap-3">
        {saved && <span role="status" className="text-sm text-muted-foreground">
          {t("saved")}
        </span>}
        <button type="button" className="btn btn-primary btn-sm" disabled={saving} onClick={() => { void save(); }}>
          {saving ? t("saving") : t("save")}
        </button>
      </div>}
    </section>
  );
}
