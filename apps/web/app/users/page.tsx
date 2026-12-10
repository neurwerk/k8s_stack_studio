"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";
import { UserTable } from "@/components/user-table";
import { fetchRecentSignins, fetchSortedUsers, fetchUsers } from "@/lib/api/admin";
import { useIsKeycloakAdmin } from "@/lib/auth/roles";
import type { KeycloakUser, RecentSignins, UserSortKey } from "@/lib/api/admin";

export default function UsersPage() {
  const t = useTranslations("directory");
  const isAdmin = useIsKeycloakAdmin();
  const [users, setUsers] = useState<KeycloakUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [first, setFirst] = useState(0);
  const [sort, setSort] = useState<{ key: UserSortKey; direction: "asc" | "desc" } | null>(null);
  const [total, setTotal] = useState<number | null>(null);
  const [activity, setActivity] = useState<RecentSignins | null>(null);
  const [activityLoading, setActivityLoading] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    if (!isAdmin) {
      setLoading(false);
      return () => {
        controller.abort();
      };
    }
    setLoading(true);
    setError(null);
    setActivity(null);
    setActivityLoading(false);
    const timer = setTimeout(
      () => {
        void (sort
          ? fetchSortedUsers(sort.key, sort.direction, search, first, signal)
          : fetchUsers(search || undefined, first, signal).then((items) => ({ items, total: null, activity: null })))
          .then(async (data) => {
            if (signal.aborted) return;
            setUsers(data.items);
            setTotal(data.total);
            setActivity(data.activity);
            setLoading(false);
            if (!data.items.length || data.activity) return;
            setActivityLoading(true);
            try {
              const result = await fetchRecentSignins(
                data.items.map((user) => user.id),
                signal,
              );
              if (!signal.aborted) setActivity(result);
            } catch {
              // Event permissions or availability must not hide the user page.
              if (!signal.aborted) setActivity(null);
            } finally {
              if (!signal.aborted) setActivityLoading(false);
            }
          })
          .catch(() => {
            if (!signal.aborted) {
              setError("usersFailed");
              setLoading(false);
            }
          });
      },
      search ? 300 : 0,
    );

    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [isAdmin, search, first, sort]);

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

  return (
    <div className="mx-auto max-w-[1600px] p-4 sm:p-6">
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{t("users")}</h1>
        <input
          type="text"
          aria-label={t("searchUsers")}
          placeholder={t("userHint")}
          value={search}
          onChange={(e) => {
            setSearch(e.target.value);
            setFirst(0);
          }}
          className="input input-bordered bg-base-100 text-sm"
        />
      </div>

      <p className="mb-4 text-sm text-muted-foreground">
        {t("recentHelp")}
      </p>
      <UserTable
        users={users}
        loading={loading}
        error={error}
        activity={activity}
        activityLoading={activityLoading}
        sort={sort}
        onSort={(key) => {
          setFirst(0);
          setSort((previous) => ({ key, direction: previous?.key === key && previous.direction === "asc" ? "desc" : "asc" }));
        }}
      />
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
          disabled={loading || !!error || (total === null ? users.length < 25 : first + 25 >= total)}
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
