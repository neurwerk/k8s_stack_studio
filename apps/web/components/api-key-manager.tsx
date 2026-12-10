"use client";

import { useLocale, useTranslations } from "next-intl";
import { BellRing, KeyIcon, Loader2, Plus, XCircle } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { inheritedNoticeOverrides, NoticeControls, NoticeSettings } from "@/components/notice-preferences";
import { getNoticePreferences, saveNoticeOverrides } from "@/lib/api/notice-preferences";
import type { NoticeOverrides, NoticePreferences } from "@/lib/api/notice-preferences";
import {
  createApiKey,
  fetchAgentGatewayPermissions,
  fetchApiKeys,
  revokeApiKey,
} from "@/lib/api/admin";
import type { ApiKey, ApiKeyCreated } from "@/lib/api/admin";

interface ApiKeyManagerProps {
  userId: string;
  canManage: boolean;
  isSelf?: boolean;
  noticeAvailable?: boolean;
  asPage?: boolean;
}

const API_KEY_NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._\x2d]{0,63}$/;

export function ApiKeyManager({ userId, canManage, isSelf = false, noticeAvailable = false, asPage = false }: ApiKeyManagerProps) {
  const t = useTranslations("keys");
  const locale = useLocale();
  function formatDate(value: string): string {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? t("unavailable") : date.toLocaleDateString(locale);
  }

  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [permissions, setPermissions] = useState<string[]>([]);
  const [permissionsLoading, setPermissionsLoading] = useState(false);
  const [permissionsError, setPermissionsError] = useState<string | null>(null);
  const [newKeyName, setNewKeyName] = useState("");
  const [selectedPermissions, setSelectedPermissions] = useState<string[]>([]);
  const [expiresInDays, setExpiresInDays] = useState("90");
  const [newKeyResult, setNewKeyResult] = useState<ApiKeyCreated | null>(null);
  const [createdExpiryDays, setCreatedExpiryDays] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [noticeKeyId, setNoticeKeyId] = useState<string | null>(null);
  const [noticeProfile, setNoticeProfile] = useState<NoticePreferences | null>(null);
  const [noticeOverrides, setNoticeOverrides] = useState<NoticeOverrides>(inheritedNoticeOverrides);
  const [noticeLoading, setNoticeLoading] = useState(false);
  const [noticeLoadError, setNoticeLoadError] = useState<string | null>(null);
  const [noticeSaveError, setNoticeSaveError] = useState<string | null>(null);
  const [noticesSaved, setNoticesSaved] = useState(false);
  const keyRequestId = useRef(0);
  const permissionRequestId = useRef(0);
  const noticeRequestId = useRef(0);
  const selectAllPermissionsRef = useRef<HTMLInputElement>(null);

  const loadKeys = useCallback(async () => {
    const requestId = ++keyRequestId.current;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchApiKeys(userId);
      if (requestId === keyRequestId.current) setKeys(data);
    } catch {
      if (requestId === keyRequestId.current)
        setError("loadError");
    } finally {
      if (requestId === keyRequestId.current) setLoading(false);
    }
  }, [userId]);

  const loadPermissions = useCallback(async () => {
    const requestId = ++permissionRequestId.current;
    setPermissionsLoading(true);
    setPermissionsError(null);
    try {
      const data = await fetchAgentGatewayPermissions(userId);
      if (requestId === permissionRequestId.current) {
        setPermissions(data);
        setSelectedPermissions((current) =>
          current.filter((permission) => data.includes(permission)),
        );
      }
    } catch {
      if (requestId === permissionRequestId.current) {
        setPermissions([]);
        setSelectedPermissions([]);
        setPermissionsError("permissionsError");
      }
    } finally {
      if (requestId === permissionRequestId.current) setPermissionsLoading(false);
    }
  }, [userId]);

  useEffect(() => {
    void loadKeys();
    return () => {
      keyRequestId.current += 1;
    };
  }, [loadKeys]);

  useEffect(() => {
    permissionRequestId.current += 1;
    noticeRequestId.current += 1;
    setShowCreateForm(false);
    setPermissions([]);
    setSelectedPermissions([]);
    setPermissionsError(null);
    setNewKeyResult(null);
    setCreatedExpiryDays(null);
    setNoticeProfile(null);
    setNoticeOverrides(inheritedNoticeOverrides());
    setNoticeLoadError(null);
    setNoticeSaveError(null);
  }, [userId]);

  const loadNoticeProfile = () => {
    const requestId = ++noticeRequestId.current;
    setNoticeLoading(true);
    setNoticeLoadError(null);
    void getNoticePreferences()
      .then((profile) => {
        if (requestId === noticeRequestId.current) setNoticeProfile(profile);
      })
      .catch(() => {
        if (requestId === noticeRequestId.current)
          setNoticeLoadError("noticeError");
      })
      .finally(() => {
        if (requestId === noticeRequestId.current) setNoticeLoading(false);
      });
  };

  const openCreateForm = () => {
    setShowCreateForm(true);
    setNewKeyResult(null);
    setPermissions([]);
    setSelectedPermissions([]);
    setPermissionsError(null);
    setNoticeOverrides(inheritedNoticeOverrides());
    setNoticeProfile(null);
    setNoticeSaveError(null);
    setNoticesSaved(false);
    void loadPermissions();
    if (isSelf && noticeAvailable) loadNoticeProfile();
  };

  const closeCreateForm = () => {
    permissionRequestId.current += 1;
    noticeRequestId.current += 1;
    setShowCreateForm(false);
    setPermissionsLoading(false);
    setNoticeLoading(false);
    setPermissionsError(null);
  };

  const expiry = Number(expiresInDays);
  const validExpiry = Number.isInteger(expiry) && expiry >= 1 && expiry <= 365;
  const validKeyName = API_KEY_NAME_PATTERN.test(newKeyName);
  const canCreate =
    validKeyName && selectedPermissions.length > 0 && validExpiry && !permissionsLoading && !noticeLoading;
  const allPermissionsSelected =
    permissions.length > 0 && selectedPermissions.length === permissions.length;

  useEffect(() => {
    if (selectAllPermissionsRef.current) {
      selectAllPermissionsRef.current.indeterminate =
        selectedPermissions.length > 0 && !allPermissionsSelected;
    }
  }, [allPermissionsSelected, selectedPermissions.length]);

  const handleCreate = async () => {
    if (!canCreate) return;
    setCreating(true);
    setPermissionsError(null);
    const chosenNotices = noticeOverrides;
    try {
      const result = await createApiKey(userId, {
        name: newKeyName.trim(),
        permissions: selectedPermissions,
        expires_in_days: expiry,
      });
      setNewKeyResult(result);
      setCreatedExpiryDays(expiry);
      setNewKeyName("");
      closeCreateForm();
      await loadKeys();
      if (isSelf && noticeAvailable && Object.values(chosenNotices).some((value) => value !== null)) {
        try {
          await saveNoticeOverrides(result.id, chosenNotices);
          setNoticesSaved(true);
        } catch {
          setNoticeSaveError("noticeSaveError");
          setNoticeKeyId(result.id);
        }
      }
    } catch {
      setPermissionsError("createError");
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (keyId: string) => {
    setActionLoading(keyId);
    setError(null);
    try {
      await revokeApiKey(userId, keyId);
      if (noticeKeyId === keyId) setNoticeKeyId(null);
      await loadKeys();
    } catch {
      setError("revokeError");
    } finally {
      setActionLoading(null);
    }
  };

  return (
    <section className="card mt-6 border border-border bg-card p-6" aria-labelledby="api-keys-heading">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        {asPage ? <h1 id="api-keys-heading" className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
          : <h2 id="api-keys-heading" className="text-lg font-semibold tracking-tight">{t("title")}</h2>}
        {canManage && (
          <button
            type="button"
            onClick={openCreateForm}
            className="btn btn-primary btn-sm gap-1.5"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
            {t("createAccess")}
          </button>
        )}
      </div>

      <p className="mb-4 text-sm text-muted-foreground">
        {t("intro")}
      </p>

      {error && (
        <div
          role="alert"
          className="alert alert-error mb-4 flex-wrap gap-2 text-sm"
        >
          <span>{t(error)}</span>
          <button
            type="button"
            onClick={() => {
              void loadKeys();
            }}
            className="underline hover:no-underline"
          >
            {t("retry")}
          </button>
        </div>
      )}

      {showCreateForm && (
        <form
          className="mb-4 rounded-lg border border-border bg-muted/30 p-4"
          aria-describedby="api-key-immutable-help"
          onSubmit={(event) => {
            event.preventDefault();
            void handleCreate();
          }}
        >
          <h3 className="text-sm font-semibold">{t("createHeading")}</h3>
          <p id="api-key-immutable-help" className="mt-1 text-sm text-muted-foreground">
            {t("immutable")}
          </p>
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="api-key-name" className="mb-2 block text-sm font-medium">
                {t("name")}
              </label>
              <input
                id="api-key-name"
                type="text"
                placeholder={t("example")}
                value={newKeyName}
                onChange={(event) => {
                  setNewKeyName(event.target.value);
                }}
                required
                maxLength={64}
                pattern={API_KEY_NAME_PATTERN.source}
                aria-describedby="api-key-name-help"
                aria-invalid={newKeyName !== "" && !validKeyName}
                 className="input input-bordered w-full bg-base-100 text-sm"
                autoFocus
              />
              <p id="api-key-name-help" className="mt-1 text-xs text-muted-foreground">
                {t("nameRules")}
              </p>
            </div>
            <div>
              <label htmlFor="api-key-expiry" className="mb-2 block text-sm font-medium">
                {t("expiry")}
              </label>
              <input
                id="api-key-expiry"
                type="number"
                min="1"
                max="365"
                required
                value={expiresInDays}
                onChange={(event) => {
                  setExpiresInDays(event.target.value);
                }}
                aria-describedby="api-key-expiry-help"
                aria-invalid={expiresInDays !== "" && !validExpiry}
                 className="input input-bordered w-full bg-base-100 text-sm"
              />
              <p id="api-key-expiry-help" className="mt-1 text-xs text-muted-foreground">
                {t("range")}
              </p>
            </div>
          </div>

          <fieldset className="mt-5 rounded-lg border border-border bg-card px-4 pb-4 pt-2">
            <legend className="px-2 text-sm font-semibold">{t("permissions")}</legend>
            <p className="text-xs text-muted-foreground">{t("choose")}</p>
            {permissionsLoading && (
              <p
                className="mt-2 flex items-center gap-2 text-sm text-muted-foreground"
                aria-live="polite"
              >
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> {t("loadingPermissions")}
              </p>
            )}
            {permissionsError && (
              <div
                role="alert"
                className="mt-2 flex flex-wrap items-center gap-2 text-sm text-destructive"
              >
                <span>{t(permissionsError)}</span>
                <button
                  type="button"
                  onClick={() => {
                    void loadPermissions();
                  }}
                  className="underline hover:no-underline"
                >
                  {t("retry")}
                </button>
              </div>
            )}
            {!permissionsLoading && !permissionsError && permissions.length === 0 && (
              <p className="mt-2 text-sm text-muted-foreground">
                {t("none")}
              </p>
            )}
            {permissions.length > 0 && (
              <div className="mt-2">
                <label className="flex items-center gap-2 rounded border border-border bg-muted/50 p-2 text-sm font-medium">
                  <input
                    ref={selectAllPermissionsRef}
                    type="checkbox"
                    className="checkbox checkbox-primary checkbox-sm"
                    checked={allPermissionsSelected}
                    disabled={permissionsLoading}
                    onChange={(event) => {
                      setSelectedPermissions(event.target.checked ? [...permissions] : []);
                    }}
                  />
                  <span>
                    {t("selectAll", { selected: selectedPermissions.length, total: permissions.length })}
                  </span>
                </label>
                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  {permissions.map((permission) => (
                    <label
                      key={permission}
                      className="flex items-center gap-2 rounded border border-border bg-background p-2 text-sm"
                    >
                      <input
                        type="checkbox"
                        className="checkbox checkbox-primary checkbox-sm"
                        checked={selectedPermissions.includes(permission)}
                        onChange={(event) => {
                          setSelectedPermissions((current) =>
                            event.target.checked
                              ? [...current, permission]
                              : current.filter((item) => item !== permission),
                          );
                        }}
                      />
                      <span className="break-all font-mono text-xs">{permission}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}
          </fieldset>

          {isSelf && noticeAvailable && (
            <fieldset className="mt-5 rounded-lg border border-border bg-card px-4 pb-4 pt-2">
              <legend className="px-2 text-sm font-semibold">{t("notices")}</legend>
              <p className="text-xs text-muted-foreground">
                {t("inherit")}
              </p>
              {noticeLoading && <p className="mt-3 text-sm text-muted-foreground">{t("loadingNotices")}</p>}
              {noticeLoadError && <p role="alert" className="mt-3 text-sm text-destructive">
                {t(noticeLoadError)}{" "}
                <button type="button" className="underline hover:no-underline"
                  onClick={loadNoticeProfile}>{t("retry")}</button>
              </p>}
              {noticeProfile && <NoticeControls values={noticeOverrides} profile={noticeProfile} isKey
                onChange={(next) => { setNoticeOverrides(next); }} />}
            </fieldset>
          )}

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="submit"
              disabled={creating || !canCreate}
              className="btn btn-primary btn-sm gap-1.5"
            >
              {creating && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
              {t("create")}
            </button>
            <button
              type="button"
              onClick={closeCreateForm}
              className="btn btn-outline btn-sm"
            >
              {t("cancel")}
            </button>
          </div>
        </form>
      )}

      {newKeyResult && (
        <div
          className="card mb-4 border border-success bg-base-100 p-4 text-sm"
          role="status"
        >
          <p className="font-semibold">{t("created")}</p>
          <p className="mt-2 break-all font-mono text-xs">{newKeyResult.api_key}</p>
          <p className="mt-2 text-xs">{t("grants", { permissions: newKeyResult.permissions.join(", ") })}</p>
          {createdExpiryDays !== null && (
            <p className="mt-1 text-xs">{t("expiresIn", { days: createdExpiryDays })}</p>
          )}
          {noticesSaved && <p className="mt-2 text-xs">{t("saved")}</p>}
          {noticeSaveError && <p role="alert" className="mt-2 text-xs text-destructive">{t(noticeSaveError)}</p>}
          <p className="mt-2 text-xs">{t("copy")}</p>
          <button
            type="button"
            onClick={() => {
              setNewKeyResult(null);
            }}
            className="mt-2 underline hover:no-underline"
          >
            {t("dismiss")}
          </button>
        </div>
      )}

      {newKeyResult && !loading && keys.length > 0 && (
        <div className="mb-4">
          <hr className="border-border" />
          <h3 className="mt-4 text-sm font-semibold">{t("savedKeys")}</h3>
        </div>
      )}

      {loading && (
        <div
          className="flex items-center justify-center py-8 text-muted-foreground"
          role="status"
          aria-live="polite"
        >
          <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" /> {t("loadingKeys")}
        </div>
      )}

      {!loading && keys.length === 0 && !error && !showCreateForm && (
        <div className="flex flex-col items-center justify-center py-8 text-muted-foreground">
          <KeyIcon className="mb-2 h-8 w-8" aria-hidden="true" />
          <p className="text-sm">{t("noKeys")}</p>
        </div>
      )}

      {!loading && keys.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="table w-full min-w-[700px] text-left text-sm">
            <thead>
              <tr className="border-b border-border text-muted-foreground">
                <th scope="col" className="px-3 py-2 font-medium">
                  {t("keyName")}
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  {t("prefix")}
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  {t("permissions")}
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  {t("expires")}
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  {t("actions")}
                </th>
              </tr>
            </thead>
            <tbody>
              {keys.map((key) => (
                <tr key={key.id} className="border-b border-border last:border-0 hover:bg-muted/50">
                  <td className="px-3 py-2 font-medium">{key.name}</td>
                  <td className="px-3 py-2 font-mono text-xs text-muted-foreground">
                    {key.key_prefix}...
                  </td>
                  <td className="max-w-64 px-3 py-2 font-mono text-xs break-words">
                    {key.permissions.join(", ")}
                  </td>
                  <td className="px-3 py-2 text-muted-foreground">{formatDate(key.expires_at)}</td>
                  <td className="px-3 py-2">
                    {!key.revoked && canManage && (
                      <button
                        type="button"
                        onClick={() => {
                          void handleRevoke(key.id);
                        }}
                        disabled={actionLoading === key.id}
                        className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {actionLoading === key.id ? (
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        ) : (
                          <XCircle className="h-3 w-3" aria-hidden="true" />
                        )}
                        {t("revoke")}
                      </button>
                    )}
                    {isSelf && noticeAvailable && !key.revoked && (
                      <button
                        type="button"
                        className="ml-2 inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-primary hover:bg-accent"
                        aria-expanded={noticeKeyId === key.id}
                        onClick={() => setNoticeKeyId(noticeKeyId === key.id ? null : key.id)}
                      >
                        <BellRing className="h-3 w-3" aria-hidden="true" />
                        {t("notices")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {isSelf && noticeAvailable && noticeKeyId && keys.some((key) => key.id === noticeKeyId && !key.revoked) && (
        <NoticeSettings key={noticeKeyId} keyId={noticeKeyId} />
      )}
    </section>
  );
}
