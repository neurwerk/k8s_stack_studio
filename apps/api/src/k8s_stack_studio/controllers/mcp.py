"""Approved catalog and personal native OAuth, with platform admission kept separate."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.lib.auth import StudioPrincipal
from k8s_stack_studio.lib.contextforge import (
    ContextForgeAccountClient,
    ContextForgeAccountError,
    ContextForgeAccountMissingError,
    ContextForgeRateLimitError,
)
from k8s_stack_studio.lib.contextforge_oauth import ContextForgeOAuthClient
from k8s_stack_studio.lib.dependencies import get_current_principal, get_settings, require_role
from k8s_stack_studio.lib.mcp_gateway import (
    McpGatewayError,
    available_tools,
    gateway_client,
    run_check,
)
from k8s_stack_studio.lib.mcp_publication import PublicationUnavailableError, personal_snapshot
from k8s_stack_studio.models.mcp import (
    McpCatalogEntry,
    McpCheckResult,
    McpConnectionStatus,
    McpConnectResponse,
    McpRegistration,
    McpTool,
)

router = APIRouter(
    prefix="/api/me/mcp", tags=["mcp"], dependencies=[Depends(require_role("studio-user"))]
)
_logger = logging.getLogger(__name__)

_NATIVE_MESSAGES = {
    "mcp-native-check-failed": (
        "Native MCP connection could not be verified. "
        "Check the connection and account status in Studio."
    ),
    "mcp-native-rejected": (
        "Native MCP authentication or access was rejected. "
        "Check the connection and account status in Studio; "
        "contact an administrator if it continues."
    ),
    "mcp-native-unavailable": "Native MCP service is temporarily unavailable. Try again later.",
    "mcp-native-configuration-error": (
        "Native MCP configuration could not be verified. Contact an administrator."
    ),
}


class PrepareAccountRequest(BaseModel):
    """Onboarding accepts no caller-supplied identity, destination or grants."""

    model_config = ConfigDict(extra="forbid")


async def _live_settings(request: Request, settings: Settings = Depends(get_settings)) -> Settings:
    try:
        live, publication = await personal_snapshot(settings)
    except PublicationUnavailableError:
        raise HTTPException(
            status_code=502,
            detail="MCP publication status is unavailable",
            headers={"Cache-Control": "no-store"},
        ) from None
    request.state.mcp_publication = publication
    return live


async def _check_caller(
    request: Request,
    settings: Settings,
    email: str,
    *,
    prepare: bool = False,
) -> None:
    client = ContextForgeAccountClient(settings, request.app.state.contextforge_admin_client)
    if prepare:
        await client.prepare_account(email)
    else:
        await client.check_account(email)


def _verified_email(principal: StudioPrincipal) -> str:
    email = principal.profile.get("email")
    if (
        not isinstance(email, str)
        or not email.isascii()
        or len(email) > 254
        or principal.profile.get("email_verified") is not True
        or not re.fullmatch(r"[^@\s/\\?#\x00-\x1f\x7f]+@[^@\s/\\?#\x00-\x1f\x7f]+", email)
    ):
        raise HTTPException(status_code=403, detail="A verified account email is required")
    return email.lower()


def _require_connections(settings: Settings = Depends(get_settings)) -> None:
    if not settings.mcp_connections_enabled:
        raise HTTPException(status_code=404, detail="Personal MCP connections are not enabled")


def _connection_admission(
    integration_id: str, principal: StudioPrincipal, settings: Settings
) -> tuple[McpRegistration, str]:
    item = next((item for item in settings.mcp_catalog if item.id == integration_id), None)
    if item is None or item.authentication_model != "individual-authentication":
        raise HTTPException(status_code=404, detail="Personal MCP connection is not available")
    if not {"llm:invoke", f"mcp:{item.id}:invoke"} <= principal.agentgateway_roles:
        raise HTTPException(status_code=403, detail="Missing approved MCP invocation permission")
    return item, _verified_email(principal)


def _native_unavailable(error: Exception | None = None) -> HTTPException:
    if isinstance(error, ContextForgeRateLimitError):
        return HTTPException(
            status_code=429,
            detail="Connection checks are temporarily rate limited",
            headers={"Cache-Control": "no-store", "Retry-After": str(error.retry_after)},
        )
    code = error.code if isinstance(error, ContextForgeAccountError) else "mcp-native-unavailable"
    _logger.warning(
        "MCP native failure: category=%s stage=%s status=%s",
        code,
        error.stage if isinstance(error, ContextForgeAccountError) else "native-admission",
        error.upstream_status if isinstance(error, ContextForgeAccountError) else None,
    )
    return HTTPException(
        status_code=502,
        detail=_NATIVE_MESSAGES[code],
        headers={"Cache-Control": "no-store", "X-MCP-Error-Code": code},
    )


@router.post("/{integration_id}/connect", dependencies=[Depends(_require_connections)])
async def connect(
    integration_id: str,
    body: PrepareAccountRequest,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> McpConnectResponse:
    """Connect/reconnect only by user intent; never accept browser identity or destinations."""
    item, email = _connection_admission(integration_id, principal, settings)
    # Bearer-only Studio auth already prevents ambient-cookie CSRF; also require
    # the operator-approved browser origin for this state-changing OAuth action.
    if request.headers.get("origin") != settings.contextforge_oauth_studio_origin:
        raise HTTPException(status_code=403, detail="Approved Studio origin is required")
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(30):
            await _check_caller(request, settings, email, prepare=True)
            authorization_url, name, binding = await ContextForgeOAuthClient(
                settings, request.app.state.contextforge_oauth_client, email
            ).authorize(item)
    except (ContextForgeAccountError, TimeoutError) as exc:
        raise _native_unavailable(exc) from None
    callback = urlsplit(settings.contextforge_oauth_callback_url)
    if binding is not None:
        response.set_cookie(
            "__Host-" + name, binding, max_age=300, secure=True, httponly=True, samesite="lax"
        )
    return McpConnectResponse(
        authorization_url=authorization_url,
        callback_origin=f"{callback.scheme}://{callback.netloc}",
    )


@router.get("/{integration_id}/status", dependencies=[Depends(_require_connections)])
async def connection_status(
    integration_id: str,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> McpConnectionStatus:
    """Recheck account, fixed-team membership and grants without restoring revoked access."""
    item, email = _connection_admission(integration_id, principal, settings)
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(30):
            await _check_caller(request, settings, email)
            return await ContextForgeOAuthClient(
                settings, request.app.state.contextforge_oauth_client, email
            ).status(item)
    except (ContextForgeAccountError, TimeoutError) as exc:
        raise _native_unavailable(exc) from None


@router.post("/connections")
async def connection_statuses(
    body: PrepareAccountRequest,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> dict[str, McpConnectionStatus]:
    """Verify the caller once per refresh, then read permitted personal connections."""
    response.headers["Cache-Control"] = "no-store"
    permitted = [
        item
        for item in settings.mcp_catalog
        if {"llm:invoke", f"mcp:{item.id}:invoke"} <= principal.agentgateway_roles
    ]
    items = [
        item
        for item in permitted
        if settings.mcp_connections_enabled
        and item.authentication_model == "individual-authentication"
    ]
    # Shared and unauthenticated integrations have no Connect action for first use.
    prepare = bool(
        settings.mcp_catalog_enabled
        and settings.mcp_gateway_url
        and settings.contextforge_account_onboarding_enabled
        and any(
            item.authentication_model != "individual-authentication"
            and (
                not settings.contextforge_publication_status_path
                or (
                    (status := request.state.mcp_publication.get(item.id))
                    and status.state == "published"
                )
            )
            for item in permitted
        )
    )
    if not items and not prepare:
        return {}
    email = _verified_email(principal)
    try:
        async with asyncio.timeout(30):
            await _check_caller(request, settings, email, prepare=prepare)
    except ContextForgeAccountMissingError:
        return {
            item.id: McpConnectionStatus(status="connect required", checked_at=datetime.now(UTC))
            for item in items
        }
    except (ContextForgeAccountError, TimeoutError) as exc:
        raise _native_unavailable(exc) from None
    if not items:
        return {}
    client = ContextForgeOAuthClient(settings, request.app.state.contextforge_oauth_client, email)
    return await _batch_statuses(client, items)


async def _batch_statuses(
    client: ContextForgeOAuthClient, items: list[McpRegistration]
) -> dict[str, McpConnectionStatus]:
    results: dict[str, McpConnectionStatus] = {}
    for offset in range(0, len(items), 100):
        batch = items[offset : offset + 100]
        try:
            async with asyncio.timeout(15):
                results.update(await client.statuses(batch))
        except ContextForgeRateLimitError as exc:
            for item in items[offset:]:
                results[item.id] = McpConnectionStatus(
                    status="status unavailable",
                    retry_after=exc.retry_after,
                    message="Connection checks are temporarily rate limited.",
                )
            break
        except (ContextForgeAccountError, TimeoutError):
            for item in batch:
                results[item.id] = McpConnectionStatus(status="status unavailable")
    for result in results.values():
        if result.status == "status unavailable":
            result.message = result.message or "Could not check the saved connection."
        else:
            result.checked_at = datetime.now(UTC)
    return results


def _tool_admission(
    integration_id: str, principal: StudioPrincipal, settings: Settings, request: Request
) -> McpRegistration:
    if not (
        settings.mcp_catalog_enabled
        and settings.mcp_gateway_url
        and settings.contextforge_account_onboarding_enabled
    ):
        raise HTTPException(status_code=404, detail="MCP checks are not enabled")
    item = next((item for item in settings.mcp_catalog if item.id == integration_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="MCP integration is not available")
    if not {"llm:invoke", f"mcp:{item.id}:invoke"} <= principal.agentgateway_roles:
        raise HTTPException(status_code=403, detail="Missing approved MCP invocation permission")
    # The chart's live publication snapshot is an access boundary, not just a
    # display hint. A pending/error integration must never run personal checks.
    if settings.contextforge_publication_status_path and (
        request.state.mcp_publication.get(item.id) is None
        or request.state.mcp_publication[item.id].state != "published"
    ):
        raise HTTPException(status_code=404, detail="MCP tools are not published")
    return item


def _gateway_error(error: McpGatewayError) -> HTTPException:
    headers = {"Cache-Control": "no-store"}
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    return HTTPException(status_code=error.status, detail=str(error), headers=headers)


async def _prepare_tool_caller(
    request: Request, principal: StudioPrincipal, settings: Settings
) -> str:
    # The middleware has already verified this bearer token. Forward only this
    # credential; the gateway independently verifies identity and invocation grants.
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A signed-in caller is required")
    try:
        async with asyncio.timeout(30):
            await _check_caller(request, settings, _verified_email(principal), prepare=True)
    except (ContextForgeAccountError, TimeoutError) as exc:
        raise _native_unavailable(exc) from None
    return authorization


@router.post("/{integration_id}/tools")
async def list_tools(
    integration_id: str,
    body: PrepareAccountRequest,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> list[McpTool]:
    """User-requested discovery prepares their account, never uses an operator token."""
    response.headers["Cache-Control"] = "no-store"
    item = _tool_admission(integration_id, principal, settings, request)
    authorization = await _prepare_tool_caller(request, principal, settings)
    try:
        async with gateway_client(settings, item, authorization) as client:
            return await available_tools(client, item)
    except McpGatewayError as exc:
        raise _gateway_error(exc) from None


@router.post("/{integration_id}/checks/{check_id}")
async def check_tool(
    integration_id: str,
    check_id: int,
    body: PrepareAccountRequest,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> McpCheckResult:
    """Execute only the chart-selected tool and arguments; no browser tool inputs."""
    response.headers["Cache-Control"] = "no-store"
    item = _tool_admission(integration_id, principal, settings, request)
    if not 0 <= check_id < len(item.checks):
        raise HTTPException(status_code=404, detail="MCP check is not configured")
    authorization = await _prepare_tool_caller(request, principal, settings)
    try:
        async with gateway_client(settings, item, authorization) as client:
            return await run_check(client, item, item.checks[check_id])
    except McpGatewayError as exc:
        raise _gateway_error(exc) from None


@router.post("/account")
async def prepare_account(
    body: PrepareAccountRequest,
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> dict[str, str]:
    """Prepare a native account only after verified Studio and MCP admission."""
    if not settings.contextforge_account_onboarding_enabled:
        raise HTTPException(status_code=404, detail="MCP account onboarding is not enabled")
    if not any(
        {"llm:invoke", f"mcp:{item.id}:invoke"} <= principal.agentgateway_roles
        for item in settings.mcp_catalog
    ):
        raise HTTPException(status_code=403, detail="Missing approved MCP invocation permission")
    email = _verified_email(principal)
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(30):
            await _check_caller(request, settings, email, prepare=True)
    except (ContextForgeAccountError, TimeoutError):
        raise HTTPException(
            status_code=502,
            detail="Native MCP account preparation is unavailable",
            headers={"Cache-Control": "no-store"},
        ) from None
    return {"status": "ready"}


@router.get("/catalog")
async def get_catalog(
    request: Request,
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    settings: Settings = Depends(_live_settings),
) -> list[McpCatalogEntry]:
    """Return only fixed operator labels and the verified caller's platform permission."""
    if not settings.mcp_catalog_enabled:
        raise HTTPException(status_code=404, detail="MCP catalog is not enabled")
    response.headers["Cache-Control"] = "no-store"
    return [
        McpCatalogEntry(
            id=item.id,
            name=item.name,
            authentication_model=item.authentication_model,
            permitted={"llm:invoke", f"mcp:{item.id}:invoke"} <= principal.agentgateway_roles,
            publication=request.state.mcp_publication.get(item.id),
            connection_status=(
                "status unavailable"
                if item.authentication_model == "individual-authentication"
                else None
            ),
        )
        for item in settings.mcp_catalog
    ]
