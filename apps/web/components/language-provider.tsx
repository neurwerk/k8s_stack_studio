"use client";

import { NextIntlClientProvider } from "next-intl";
import { createContext, useContext, useEffect, useState, useSyncExternalStore } from "react";
import { browserLanguage, type Language } from "@/lib/language";
import en from "@/messages/en.json";
import nl from "@/messages/nl.json";
import de from "@/messages/de.json";

const catalogs = { en, nl, de };

function subscribe(notify: () => void) {
  window.addEventListener("languagechange", notify);
  return () => { window.removeEventListener("languagechange", notify); };
}

interface Preference {
  language: Language | null;
  setLanguage: (language: Language | null) => void;
}

const LanguageContext = createContext<Preference | null>(null);

export function useLanguagePreference() {
  const context = useContext(LanguageContext);
  if (!context) throw new Error("Missing language provider");
  return context;
}

export function LanguageProvider({ children, initial = null, browserDefault }: {
  children: React.ReactNode;
  initial?: Language | null;
  browserDefault: Language;
}) {
  const [language, setLanguage] = useState(initial);
  const detected = useSyncExternalStore(subscribe, () => browserLanguage(navigator.languages), () => browserDefault);
  const locale = language ?? detected;
  useEffect(() => { document.documentElement.lang = locale; }, [locale]);

  return (
    <LanguageContext.Provider value={{ language, setLanguage }}>
      <NextIntlClientProvider locale={locale} messages={catalogs[locale]} timeZone="UTC">
        {children}
      </NextIntlClientProvider>
    </LanguageContext.Provider>
  );
}
