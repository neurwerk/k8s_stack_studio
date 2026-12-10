import { useTranslations } from "next-intl";
import type { AdminRole, AdminRoleMappings } from "@/lib/api/admin";

export function RoleList({ roles }: { roles: AdminRole[] }) {
  const t = useTranslations("directory");
  if (!roles.length) return <p className="text-sm text-muted-foreground">{t("none")}</p>;
  return (
    <div className="flex flex-wrap gap-2">
      {roles.map((role) => (
        <span
          key={role.id}
          className="badge badge-ghost h-auto max-w-full break-all py-1 font-mono text-xs"
          title={role.description || undefined}
        >
          {role.name}
          {role.composite ? t("suffix") : ""}
        </span>
      ))}
    </div>
  );
}

export function RoleMappings({ mappings }: { mappings: AdminRoleMappings }) {
  const t = useTranslations("directory");
  return (
    <div className="space-y-4">
      <div>
        <h4 className="mb-2 text-sm font-medium">{t("realm")}</h4>
        <RoleList roles={mappings.realm_roles} />
      </div>
      <div>
        <h4 className="mb-2 text-sm font-medium">{t("appRoles")}</h4>
        {!mappings.clients.length && <p className="text-sm text-muted-foreground">{t("none")}</p>}
        <div className="space-y-3">
          {mappings.clients.map((client) => (
            <div key={client.id}>
              <p className="mb-1 font-mono text-xs text-muted-foreground">{client.client_id}</p>
              <RoleList roles={client.roles} />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
