"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import { fetchRealmRoles } from "@/lib/api/admin";
import type { AdminRole } from "@/lib/api/admin";
import { useIsKeycloakAdmin } from "@/lib/auth/roles";

export default function RolesPage() {
  const t = useTranslations("directory");
  const isAdmin = useIsKeycloakAdmin();
  const [roles, setRoles] = useState<AdminRole[]>([]);
  const [search, setSearch] = useState("");
  const [first, setFirst] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    if (!isAdmin) {
      return () => {
        controller.abort();
      };
    }
    const timer = setTimeout(
      () => {
        setLoading(true);
        setError(null);
        void fetchRealmRoles(search || undefined, first, controller.signal)
          .then((page) => {
            if (!controller.signal.aborted) {
              setRoles(page.items);
              setHasMore(page.has_more);
            }
          })
          .catch(() => {
            if (!controller.signal.aborted)
              setError("roleFailed");
          })
          .finally(() => {
            if (!controller.signal.aborted) setLoading(false);
          });
      },
      search ? 300 : 0,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [isAdmin, search, first]);

  if (!isAdmin)
    return (
      <div className="flex h-full items-center justify-center text-sm text-error">
        {t("adminRole")}
      </div>
    );

  return (
    <div className="mx-auto max-w-[1600px] p-4 sm:p-6">
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{t("roles")}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {t("rolesIntro")}
          </p>
        </div>
        <input
          aria-label={t("searchRoles")}
          placeholder={t("rolesHint")}
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setFirst(0);
          }}
          className="input input-bordered bg-base-100 text-sm"
        />
      </div>
      {error && (
        <div className="alert alert-error mb-4 text-sm" role="alert">
          {t(error)}
        </div>
      )}
      <div className="overflow-x-auto rounded-lg border border-border bg-card">
        <table className="table w-full text-left text-sm">
          <thead className="border-b border-border text-muted-foreground">
            <tr>
              <th className="px-4 py-3">{t("role")}</th>
              <th className="px-4 py-3">{t("description")}</th>
              <th className="px-4 py-3">{t("type")}</th>
            </tr>
          </thead>
          <tbody>
            {roles.map((role) => (
              <tr key={role.id} className="border-b border-border last:border-0">
                <td className="px-4 py-3 font-mono text-xs font-medium">{role.name}</td>
                <td className="px-4 py-3 text-muted-foreground">{role.description || "—"}</td>
                <td className="px-4 py-3">{role.composite ? t("composite") : t("single")}</td>
              </tr>
            ))}
            {!loading && !error && !roles.length && (
              <tr>
                <td colSpan={3} className="px-4 py-8 text-center text-muted-foreground">
                  {t("noneRoles")}
                </td>
              </tr>
            )}
            {loading && (
              <tr>
                <td colSpan={3} className="px-4 py-8 text-center text-muted-foreground">
                  {t("loadingRoles")}
                </td>
              </tr>
            )}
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
