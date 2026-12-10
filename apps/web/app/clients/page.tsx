"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import Link from "next/link";
import { fetchClients } from "@/lib/api/admin";
import { useIsKeycloakAdmin } from "@/lib/auth/roles";
import type { KeycloakClient } from "@/lib/api/admin";

export default function ClientsPage() {
  const t = useTranslations("directory");
  const isAdmin = useIsKeycloakAdmin();
  const [clients, setClients] = useState<KeycloakClient[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [first, setFirst] = useState(0);
  const [hasMore, setHasMore] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    if (!isAdmin) {
      setLoading(false);
      return () => {
        controller.abort();
      };
    }
    setLoading(true);
    setError(null);

    fetchClients(first, controller.signal)
      .then((page) => {
        if (!controller.signal.aborted) {
          setClients(page.items);
          setHasMore(page.has_more);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("clientsFailed");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [isAdmin, first]);

  if (!isAdmin) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="alert alert-error max-w-md flex-col p-6 text-center text-sm">
          <p className="font-semibold">{t("denied")}</p>
          <p className="mt-1">
            {t("adminRole")}
          </p>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-muted-foreground animate-pulse">{t("loadingClients")}</div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-6">
        <div className="alert alert-error text-sm" role="alert">
          {t(error)}
        </div>
      </div>
    );
  }

  if (clients.length === 0) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-center text-muted-foreground">
          <p className="text-sm font-medium">{t("noClients")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[1600px] p-4 sm:p-6">
      <h1 className="mb-6 text-2xl font-semibold tracking-tight">{t("clientsTitle")}</h1>
      <p className="mb-4 text-sm text-muted-foreground">
        {t("clientsIntro")}
      </p>

      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="table w-full text-left text-sm">
          <thead>
            <tr className="border-b border-border text-muted-foreground">
              <th className="px-4 py-3 font-medium">{t("clientId")}</th>
              <th className="px-4 py-3 font-medium">{t("name")}</th>
              <th className="px-4 py-3 font-medium">{t("description")}</th>
              <th className="px-4 py-3 font-medium">{t("status")}</th>
              <th className="px-4 py-3 font-medium">{t("access")}</th>
            </tr>
          </thead>
          <tbody>
            {clients.map((client) => (
              <tr
                key={client.id}
                className="border-b border-border transition-colors hover:bg-muted/50"
              >
                <td className="px-4 py-3 font-mono text-xs font-medium">
                  <Link href={`/clients/${client.id}`} className="hover:underline">
                    {client.client_id}
                  </Link>
                </td>
                <td className="px-4 py-3">{client.name || "—"}</td>
                <td className="px-4 py-3 text-muted-foreground">{client.description || "—"}</td>
                <td className="px-4 py-3">
                  {client.enabled ? (
                    <span className="badge badge-success badge-outline text-xs font-medium">
                      {t("enabled")}
                    </span>
                  ) : (
                    <span className="badge badge-error badge-outline text-xs font-medium">
                      {t("disabled")}
                    </span>
                  )}
                </td>
                <td className="px-4 py-3 text-muted-foreground">
                  {client.public ? t("public") : t("confidential")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-4 flex items-center gap-4 text-sm">
        <button
          className="btn btn-outline btn-sm"
          disabled={loading || first === 0}
          onClick={() => {
            setFirst(Math.max(0, first - 25));
          }}
        >
          {t("previous")}
        </button>
        <span>{t("page", { page: first / 25 + 1 })}</span>
        <button
          className="btn btn-outline btn-sm"
          disabled={loading || !!error || !hasMore}
          onClick={() => {
            setFirst(first + 25);
          }}
        >
          {t("next")}
        </button>
      </div>
    </div>
  );
}
