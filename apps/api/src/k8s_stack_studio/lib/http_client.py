"""HTTP client factories and lifespan management for app.state clients."""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.lib.exceptions import PiiEngineTlsConfigError
from k8s_stack_studio.lib.mcp_credentials import McpActivation, McpCredentials
from k8s_stack_studio.lib.monitoring import Monitoring


def _create_client(verify: str | bool = True, *, trust_env: bool = True) -> httpx.AsyncClient:
    """Build the shared client, optionally verifying TLS against a CA bundle.

    Args:
        verify: Path to a CA cert bundle, the system trust store by default, or
            ``False`` for a caller-validated loopback-only development client.
        trust_env: Whether to honor ambient HTTP proxy and CA environment variables.
    """
    return httpx.AsyncClient(
        timeout=httpx.Timeout(15.0),
        verify=verify,
        trust_env=trust_env,
    )


def _create_pii_engine_client(settings: Settings) -> httpx.AsyncClient:
    """Build the isolated, workload-authenticated PII Engine client."""
    if not all((settings.pii_engine_client_cert, settings.pii_engine_client_key)):
        raise PiiEngineTlsConfigError
    if not settings.pii_engine_allow_insecure_local and not settings.pii_engine_ca_cert:
        raise PiiEngineTlsConfigError

    if settings.pii_engine_allow_insecure_local:
        tls_context = ssl.create_default_context()
        tls_context.check_hostname = False
        tls_context.verify_mode = ssl.CERT_NONE
    else:
        tls_context = ssl.create_default_context(cafile=settings.pii_engine_ca_cert)
    tls_context.load_cert_chain(
        certfile=settings.pii_engine_client_cert,
        keyfile=settings.pii_engine_client_key,
    )
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.pii_engine_timeout),
        verify=tls_context,
        trust_env=False,
    )


@asynccontextmanager
async def http_client_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Attach a shared httpx.AsyncClient to ``app.state.http_client``."""
    settings = Settings()
    async with AsyncExitStack() as stack:
        app.state.http_client = await stack.enter_async_context(_create_client())
        app.state.agentgateway_client = await stack.enter_async_context(
            _create_client(trust_env=False)
        )
        if settings.monitoring is not None:
            client = await stack.enter_async_context(_create_client(trust_env=False))
            app.state.monitoring = Monitoring(client, settings.monitoring, settings.usage_timezone)
        app.state.opensearch_client = await stack.enter_async_context(
            _create_client(verify=settings.opensearch_tls_verify, trust_env=False)
        )
        app.state.pii_engine_client = await stack.enter_async_context(
            _create_pii_engine_client(settings)
        )
        if settings.llm_logs_enabled:
            app.state.langfuse_client = await stack.enter_async_context(
                _create_client(trust_env=False)
            )
        if settings.contextforge_account_onboarding_enabled:
            app.state.contextforge_admin_client = await stack.enter_async_context(
                _create_client(verify=settings.contextforge_ca_cert or True, trust_env=False)
            )
        if settings.mcp_connections_enabled:
            # Separate cookie-free proxy client. Never attach the provisioning token.
            app.state.contextforge_oauth_client = await stack.enter_async_context(
                _create_client(verify=settings.contextforge_ca_cert or True, trust_env=False)
            )
        if settings.mcp_setup_enabled:
            bao = await stack.enter_async_context(
                _create_client(verify=settings.mcp_openbao_ca_cert, trust_env=False)
            )
            kube = await stack.enter_async_context(
                _create_client(verify=settings.mcp_kubernetes_ca_cert, trust_env=False)
            )
            app.state.mcp_credentials = McpCredentials(settings, bao)
            app.state.mcp_activation = McpActivation(settings, kube, app.state.agentgateway_client)
        yield
