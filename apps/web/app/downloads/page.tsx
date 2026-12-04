"use client";

import { useEffect, useState } from "react";
import { fetchDownloads } from "@/lib/api/downloads";
import type { DownloadEntry } from "@/lib/api/downloads";
import { useVerifiedSession } from "@/lib/auth/session-context";

const emptyCatalog = (
  <p className="text-sm text-muted-foreground">No downloads are configured for this Studio.</p>
);

function DownloadList() {
  const [catalog, setCatalog] = useState<Record<string, DownloadEntry> | "loading" | "error">("loading");

  useEffect(() => {
    const controller = new AbortController();
    fetchDownloads(controller.signal)
      .then(setCatalog)
      .catch(() => {
        if (!controller.signal.aborted) setCatalog("error");
      });
    return () => { controller.abort(); };
  }, []);

  if (catalog === "loading") {
    return <p role="status" className="text-sm text-muted-foreground">Loading downloads…</p>;
  }
  if (catalog === "error") {
    return <p role="alert" className="alert alert-error">Couldn’t load downloads. Refresh the page to try again.</p>;
  }
  const entries = Object.entries(catalog);
  if (!entries.length) return emptyCatalog;

  return entries.map(([id, entry]) => (
    <section key={id} aria-labelledby={`title-${id}`} className="card gap-4 border border-border bg-card p-4 sm:p-6">
      <h2 id={`title-${id}`} className="break-words text-xl font-semibold">{entry.title}</h2>
      {/* The API reconstructs descriptions from allowed markup and approved link targets. */}
      <div
        className="space-y-3 break-words text-sm leading-relaxed [&_a]:text-primary [&_a]:underline [&_h3]:font-semibold [&_h4]:font-semibold [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5 [&_pre]:overflow-x-auto"
        dangerouslySetInnerHTML={{ __html: entry.description }}
      />
    </section>
  ));
}

export default function DownloadsPage() {
  const available = useVerifiedSession().downloads_available;
  return (
    <div className="mx-auto max-w-4xl space-y-6 p-4 sm:p-6">
      <header className="space-y-1">
        <h1 className="text-3xl font-semibold tracking-tight">Downloads</h1>
        <p className="text-sm text-muted-foreground">Software available from this Studio.</p>
      </header>
      {available ? <DownloadList /> : emptyCatalog}
    </div>
  );
}
