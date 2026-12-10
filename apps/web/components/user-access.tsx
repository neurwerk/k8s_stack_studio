"use client";

import { useTranslations } from "next-intl";
import Link from "next/link";
import type { AdminGroup } from "@/lib/api/admin";

export function UserAccess({ groups, groupsTruncated, error, canViewGroup }: {
  groups?: AdminGroup[];
  groupsTruncated: boolean;
  error: boolean;
  canViewGroup: boolean;
}) {
  const t = useTranslations("profile");
  return (
    <section aria-label={t("memberships")}>
      <h2 className="text-sm font-normal text-muted-foreground">{t("groups")}</h2>
      {error ? (
        <p className="mt-3 text-sm text-destructive">{t("groupsFailed")}</p>
      ) : groups === undefined ? (
        <p className="mt-3 text-sm text-muted-foreground">{t("loadingGroups")}</p>
      ) : groups.length === 0 ? (
        <p className="mt-3 text-sm text-muted-foreground">{t("noGroups")}</p>
      ) : (
        <>
          <ul className="mt-1 flex flex-wrap gap-1.5">
            {groups.map((group) => (
              <li key={group.id} title={group.path}
                className="badge badge-ghost badge-sm h-auto max-w-full break-all text-xs">
                {canViewGroup ? (
                  <Link href={`/groups/${group.id}`} className="hover:underline">
                    {group.path.split("/").filter(Boolean).at(-1) ?? group.name}
                  </Link>
                ) : (
                  <span>{group.path.split("/").filter(Boolean).at(-1) ?? group.name}</span>
                )}
              </li>
            ))}
          </ul>
          {groupsTruncated && (
            <p className="mt-3 text-xs text-muted-foreground">{t("truncated")}</p>
          )}
        </>
      )}
    </section>
  );
}
