"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { LanguageProvider } from "./language-provider";
import type { Language } from "@/lib/language";
import { useAuth } from "react-oidc-context";
import { ApiRequestError } from "@/lib/api/client";
import { fetchSession } from "@/lib/api/session";
import type { VerifiedSession } from "@/lib/api/session";
import { VerifiedSessionProvider } from "@/lib/auth/session-context";

interface AuthGuardProps {
  browserDefault: Language;
  children: React.ReactNode;
}

type SessionState =
  | { accessToken: string; status: "admitted"; session: VerifiedSession }
  | { accessToken: string; status: "denied" }
  | { accessToken: string; status: "error" };

/** Admits only verified OIDC users with the Studio application role. */
export function AuthGuard({ children, browserDefault }: AuthGuardProps) {
  const {
    activeNavigator,
    error,
    isAuthenticated,
    isLoading,
    removeUser,
    signinRedirect,
    signoutRedirect,
    user,
  } = useAuth();
  const redirectStarted = useRef(false);
  const [sessionState, setSessionState] = useState<SessionState | null>(null);
  const accessToken = user?.access_token;
  const currentSessionState = sessionState?.accessToken === accessToken ? sessionState : null;

  useEffect(() => {
    if (!isLoading && !error && !isAuthenticated && !activeNavigator && !redirectStarted.current) {
      redirectStarted.current = true;
      const { pathname, search, hash } = window.location;
      void signinRedirect({ state: { returnTo: `${pathname}${search}${hash}` } });
    }
  }, [activeNavigator, error, isAuthenticated, isLoading, signinRedirect]);

  useEffect(() => {
    if (!isAuthenticated || !accessToken) return;

    let cancelled = false;
    void fetchSession()
      .then((session) => {
        if (!cancelled) setSessionState({ accessToken, status: "admitted", session });
      })
      .catch((sessionError: unknown) => {
        if (cancelled) return;
        if (sessionError instanceof ApiRequestError && sessionError.status === 401) {
          void removeUser();
          return;
        }
        if (sessionError instanceof ApiRequestError && sessionError.status === 403) {
          setSessionState({ accessToken, status: "denied" });
          return;
        }
        setSessionState({ accessToken, status: "error" });
      });

    return () => {
      cancelled = true;
    };
  }, [accessToken, isAuthenticated, removeUser]);

  const admitted = isAuthenticated && !error && !isLoading && currentSessionState?.status === "admitted"
    ? currentSessionState.session : null;
  return (
    <LanguageProvider key={admitted?.subject ?? ""} initial={admitted?.language} browserDefault={browserDefault}>
      {admitted ? <VerifiedSessionProvider session={admitted}>{children}</VerifiedSessionProvider> :
        <AuthStatus loading={isLoading || (isAuthenticated && !currentSessionState)}
          error={Boolean(error) || currentSessionState?.status === "error"}
          denied={isAuthenticated && currentSessionState?.status === "denied"}
          isSigningOut={activeNavigator === "signoutRedirect"} signout={() => { void signoutRedirect(); }} />}
    </LanguageProvider>
  );
}

function AuthStatus({ loading, error, denied, isSigningOut, signout }: {
  loading: boolean; error: boolean; denied: boolean; isSigningOut: boolean; signout: () => void;
}) {
  const t = useTranslations("auth");
  if (loading) {
    return (
      <div className="flex h-full items-center justify-center" role="status" aria-live="polite">
        <div className="flex items-center gap-3 text-muted-foreground"><span className="loading loading-spinner loading-sm" />{t("loading")}</div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div
          className="card max-w-md border border-border bg-card p-6 text-center text-sm"
          role="alert"
        >
          <p className="font-semibold text-destructive">{t("unavailable")}</p>
          <p className="mt-1 text-muted-foreground">{t("retry")}</p>
        </div>
      </div>
    );
  }

  if (denied) {

    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div
          className="card max-w-md border border-border bg-card p-6 text-center text-sm"
          role="alert"
        >
          <h1 className="font-semibold text-destructive">{t("denied")}</h1>
          <p className="mt-1 text-muted-foreground">
            {t("denial")}
          </p>
          <button
            type="button"
            onClick={() => {
              signout();
            }}
            disabled={isSigningOut}
            className="btn btn-outline mt-4"
          >
            {isSigningOut ? t("loggingOut") : t("switch")}
          </button>
        </div>
      </div>
    );
  }

  return null;
}
