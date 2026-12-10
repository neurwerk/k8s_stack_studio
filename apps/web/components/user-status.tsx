import { useTranslations } from "next-intl";
import type { KeycloakUser } from "@/lib/api/admin";

export function UserStatus({ user }: { user: KeycloakUser }) {
  const t = useTranslations("profile");
  const enabled = user.enabled === true;
  const disabled = user.enabled === false;
  return (
    <div className="flex flex-wrap gap-1.5">
      <span
        className={`badge badge-sm font-medium ${enabled ? "badge-success badge-outline" : disabled ? "badge-error badge-outline" : "badge-ghost"}`}
      >
        {enabled ? t("enabled") : disabled ? t("disabled") : t("unknownStatus")}
      </span>
      <span
        className={`badge badge-sm font-medium ${user.email?.trim() && user.emailVerified === false ? "badge-warning badge-outline" : "badge-ghost"}`}
      >
        {!user.email?.trim()
          ? t("noEmail")
          : user.emailVerified === true
            ? t("verified")
            : user.emailVerified === false
              ? t("unverified")
              : t("unknownEmail")}
      </span>
    </div>
  );
}
