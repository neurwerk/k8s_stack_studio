"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { apiPut } from "@/lib/api/client";
import { isLanguage } from "@/lib/language";
import { useLanguagePreference } from "./language-provider";

export function ProfileLanguage() {
  const { language, setLanguage } = useLanguagePreference();
  const t = useTranslations("language");
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  async function save(value: string) {
    if (value !== "" && !isLanguage(value)) return;
    const preference = { language: value || null } as const;
    setSaving(true);
    setFailed(false);
    try {
      await apiPut("/session/language", preference);
      setLanguage(preference.language);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="card mb-4 border border-border bg-card p-6">
      <label className="flex flex-wrap items-center gap-3">
        {t("label")}
        <select className="select select-bordered" value={language ?? ""} disabled={saving}
          onChange={(event) => { void save(event.target.value); }}>
          <option value="">{t("browser")}</option>
          <option value="en" lang="en">English</option>
          <option value="nl" lang="nl">Nederlands</option>
          <option value="de" lang="de">Deutsch</option>
        </select>
      </label>
      {failed && <p role="alert" className="text-sm text-destructive">{t("failed")}</p>}
    </section>
  );
}
