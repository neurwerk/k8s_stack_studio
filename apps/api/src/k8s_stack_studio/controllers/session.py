"""Verified caller session exposed to the Studio web application."""

from __future__ import annotations

from typing import Literal, TypeGuard

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.lib.auth import StudioPrincipal
from k8s_stack_studio.lib.dependencies import get_current_principal, get_settings
from k8s_stack_studio.notice_store import session_preferences

router = APIRouter(prefix="/api/session", tags=["session"])


Language = Literal["en", "nl", "de"]


def _is_language(value: str | None) -> TypeGuard[Language]:
    return value in ("en", "nl", "de")


class LanguagePreference(BaseModel):
    """Null restores browser language detection."""

    model_config = ConfigDict(extra="forbid")
    language: Language | None


class SessionResponse(BaseModel):
    """Authorization claims from the middleware-verified access token."""

    language: Language | None = None
    subject: str
    realm_roles: list[str]
    agentgateway_roles: list[str]
    notice_preferences_available: bool
    llm_logs_available: bool
    downloads_available: bool = False
    monitoring_available: bool = False
    monitoring_usage_available: bool = False
    gateway_trust_available: bool = False
    mcp_catalog_available: bool = False
    mcp_connections_available: bool = False
    mcp_setup_available: bool = False


@router.get("")
async def get_session(
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Return stable, sorted authorization claims for the current caller."""
    ready, language = await session_preferences(settings.notice_dsn, principal.subject)
    return SessionResponse(
        language=language if _is_language(language) else None,
        subject=principal.subject,
        realm_roles=sorted(principal.roles),
        agentgateway_roles=sorted(principal.agentgateway_roles),
        notice_preferences_available=ready,
        llm_logs_available=settings.llm_logs_enabled,
        downloads_available=bool(settings.downloads),
        monitoring_available=(
            settings.monitoring is not None and "platform-admin" in principal.roles
        ),
        monitoring_usage_available=(
            settings.monitoring is not None
            and bool(settings.usage_postgres_password)
            and {"platform-admin", "langfuse-admin"} <= principal.roles
        ),
        gateway_trust_available=bool(settings.gateway_trust_file),
        mcp_catalog_available=settings.mcp_catalog_enabled,
        mcp_connections_available=settings.mcp_connections_enabled,
        mcp_setup_available=settings.mcp_setup_enabled,
    )


@router.put("/language")
async def put_language(
    preference: LanguagePreference,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(get_settings),
) -> LanguagePreference:
    """Set or clear only the authenticated account's Studio language."""
    if not settings.notice_dsn:
        raise HTTPException(503, "Profile storage unavailable")
    try:
        conn = await asyncpg.connect(settings.notice_dsn, timeout=2, command_timeout=2)
        try:
            if preference.language is None:
                await conn.execute(
                    "DELETE FROM studio_profile_preferences WHERE principal_id = $1",
                    principal.subject,
                )
            else:
                await conn.execute(
                    "INSERT INTO studio_profile_preferences (principal_id, language) "
                    "VALUES ($1, $2) "
                    "ON CONFLICT (principal_id) DO UPDATE SET language = EXCLUDED.language",
                    principal.subject,
                    preference.language,
                )
        finally:
            await conn.close()
    except (asyncpg.PostgresError, OSError, TimeoutError, ValueError) as exc:
        raise HTTPException(503, "Profile storage unavailable") from exc
    return preference
