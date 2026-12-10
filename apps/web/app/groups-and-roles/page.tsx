"use client";

import { useTranslations } from "next-intl";
import { useIsKeycloakAdmin } from "@/lib/auth/roles";

export default function GroupsAndRolesPage() {
  const t = useTranslations("directory");
  const isAdmin = useIsKeycloakAdmin();

  if (!isAdmin) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-error">
        {t("adminRole")}
      </div>
    );
  }

  return (
    <div className="p-6">
      <h1 className="text-2xl font-semibold tracking-tight">{t("groupsRoles")}</h1>
    </div>
  );
}
