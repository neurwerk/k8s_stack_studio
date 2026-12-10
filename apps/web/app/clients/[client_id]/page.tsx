"use client";

import { useTranslations } from "next-intl";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { RoleList, RoleMappings } from "@/components/role-mappings";
import { fetchClientAccess } from "@/lib/api/admin";
import type { AdminClientAccess } from "@/lib/api/admin";
import { useIsKeycloakAdmin } from "@/lib/auth/roles";

export default function ClientDetailPage() {
  const t = useTranslations("directory");
  const isAdmin = useIsKeycloakAdmin();
  const clientId = useParams().client_id as string;
  const [detail, setDetail] = useState<AdminClientAccess | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isAdmin) return;
    void fetchClientAccess(clientId)
      .then(setDetail)
      .catch(() => {
        setError("clientFailed");
      });
  }, [clientId, isAdmin]);

  if (!isAdmin)
    return (
      <div className="flex h-full items-center justify-center text-sm text-error">
        {t("adminRole")}
      </div>
    );
  if (error) return <div className="alert alert-error m-6 text-sm" role="alert">{t(error)}</div>;
  if (!detail) return <div className="p-6 text-sm text-muted-foreground">{t("loadingClient")}</div>;

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6">
      <Link
        href="/clients"
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" />
        {t("clients")}
      </Link>
      <div>
        <h1 className="text-2xl font-semibold">{detail.client.client_id}</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {detail.client.description || detail.client.name || t("client")}
        </p>
        <div className="mt-2 flex gap-2 text-xs">
          <span className="badge badge-ghost">
            {detail.client.public ? t("public") : t("confidential")}
          </span>
          <span className="badge badge-ghost">
            {detail.client.enabled ? t("enabled") : t("disabled")}
          </span>
          {detail.client.service_accounts_enabled && (
            <span className="badge badge-ghost">{t("service")}</span>
          )}
        </div>
      </div>
      <section className="card border border-border bg-card p-4 sm:p-6">
        <h2 className="mb-1 text-lg font-semibold">{t("defined")}</h2>
        <p className="mb-4 text-sm text-muted-foreground">
          {t("definedHelp")}
        </p>
        <RoleList roles={detail.defined_roles} />
        {detail.roles_truncated && (
          <p className="mt-2 text-xs text-muted-foreground">{t("limitRoles")}</p>
        )}
      </section>
      <section className="card border border-border bg-card p-4 sm:p-6">
        <h2 className="mb-1 text-lg font-semibold">{t("tokenRoles")}</h2>
        <p className="mb-4 text-sm text-muted-foreground">
          {t("tokenHelp")}
          {detail.client.full_scope_allowed
            ? t("fullScope")
            : ""}
        </p>
        <RoleMappings mappings={detail.token_scope_roles} />
      </section>
      <section className="card border border-border bg-card p-4 sm:p-6">
        <h2 className="mb-1 text-lg font-semibold">{t("assignments")}</h2>
        <p className="mb-4 text-sm text-muted-foreground">
          {t("serviceHelp")}
        </p>
        {detail.service_account_roles ? (
          <RoleMappings mappings={detail.service_account_roles} />
        ) : (
          <p className="text-sm text-muted-foreground">{t("noService")}</p>
        )}
      </section>
    </div>
  );
}
