"""FastAPI application entry point for the neurwerk studio backend.

Runs two separate ASGI apps on different ports:
  - App port (4010):     authenticated API + public version/popup callback → HTTPRoute
  - Mgmt port (4090):    /health + /metrics → internal-only (pod probes + Prometheus)
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib.metadata import version as get_version

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from starlette.status import (
    HTTP_502_BAD_GATEWAY,
    HTTP_504_GATEWAY_TIMEOUT,
)

from k8s_stack_studio import mcp_worker
from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.controllers.admin import router as admin_router
from k8s_stack_studio.controllers.api_keys import router as api_keys_router
from k8s_stack_studio.controllers.downloads import router as downloads_router
from k8s_stack_studio.controllers.gateway import router as gateway_router
from k8s_stack_studio.controllers.llm_logs import router as llm_logs_router
from k8s_stack_studio.controllers.logs import router as logs_router
from k8s_stack_studio.controllers.mcp import router as mcp_router
from k8s_stack_studio.controllers.mcp_setup import router as mcp_setup_router
from k8s_stack_studio.controllers.model_discovery import router as model_discovery_router
from k8s_stack_studio.controllers.monitoring import router as monitoring_router
from k8s_stack_studio.controllers.notice_preferences import router as notice_router
from k8s_stack_studio.controllers.oauth_callback import router as oauth_callback_router
from k8s_stack_studio.controllers.policy_engine import router as policy_engine_router
from k8s_stack_studio.controllers.session import router as session_router
from k8s_stack_studio.controllers.usage import aggregate_router as aggregate_usage_router
from k8s_stack_studio.controllers.usage import router as usage_router
from k8s_stack_studio.lib.auth import configure_auth
from k8s_stack_studio.lib.exceptions import (
    PiiEngineRequestError,
    PiiEngineTimeoutError,
    PiiEngineUnavailableError,
)
from k8s_stack_studio.lib.http_client import http_client_lifespan

_logger = logging.getLogger(__name__)


def _create_app_common() -> tuple[Settings, Instrumentator]:
    """Shared setup: settings, logging, and metrics instrumentator."""
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # OAuth callbacks carry codes/state in URLs; transport diagnostics can also
    # contain credential headers. Keep application errors, not HTTP wire details.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # MCP transport exceptions may contain private tool results or request data.
    for name in ("mcp", "httpx2"):
        logging.getLogger(name).setLevel(logging.CRITICAL)

    instrumentator = Instrumentator(
        should_group_status_codes=False,
        should_ignore_untemplated=True,
        should_respect_env_var=False,
        should_instrument_requests_inprogress=True,
        excluded_handlers=["/health", "/metrics"],
        inprogress_name="http_requests_inprogress",
        inprogress_labels=True,
    )

    return settings, instrumentator


def create_app() -> FastAPI:
    """Build the authenticated FastAPI application (port 4010)."""
    settings, _ = _create_app_common()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        _logger.info("Studio API starting (authenticated)")
        async with http_client_lifespan(_app):
            worker = (
                asyncio.create_task(mcp_worker.run(_app, settings))
                if settings.mcp_setup_enabled
                else None
            )
            try:
                yield
            finally:
                if worker:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
        _logger.info("Studio API shutting down")

    app = FastAPI(
        title="neurwerk studio",
        version=get_version("k8s-stack-studio"),
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_lifespan,
    )

    # CORS — allow the Next.js dev server origin
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- Keycloak auth middleware (deny-by-default) ---
    configure_auth(app, settings)

    # --- Routers ---
    app.include_router(policy_engine_router)
    app.include_router(admin_router)
    app.include_router(api_keys_router)
    app.include_router(downloads_router)
    app.include_router(gateway_router)
    app.include_router(model_discovery_router)
    app.include_router(monitoring_router)
    app.include_router(logs_router)
    app.include_router(llm_logs_router)
    app.include_router(usage_router)
    app.include_router(aggregate_usage_router)
    app.include_router(session_router)
    app.include_router(notice_router)
    app.include_router(mcp_router)
    app.include_router(mcp_setup_router)
    app.include_router(oauth_callback_router)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Pydantic's default errors can echo input containing an entered API key.
        if request.url.path.startswith("/api/admin/mcp"):
            return JSONResponse(status_code=422, content={"detail": "Invalid MCP setup request"})
        return await request_validation_exception_handler(request, exc)

    # --- Version endpoint (unauthenticated, public) ---
    @app.get("/api/version")
    async def version() -> dict[str, str]:
        return {"version": get_version("k8s-stack-studio")}

    # --- Exception handlers: map PII Engine domain exceptions to HTTP ---
    @app.exception_handler(PiiEngineUnavailableError)
    async def _unavailable(_req: Request, exc: PiiEngineUnavailableError) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_502_BAD_GATEWAY,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PiiEngineTimeoutError)
    async def _timeout(_req: Request, exc: PiiEngineTimeoutError) -> JSONResponse:
        return JSONResponse(
            status_code=HTTP_504_GATEWAY_TIMEOUT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PiiEngineRequestError)
    async def _analyze_error(_req: Request, exc: PiiEngineRequestError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": str(exc.detail)},
        )

    return app


def create_mgmt_app() -> FastAPI:
    """Build the unauthenticated management app (port 4090).

    Only exposes /health and /metrics — no auth, no CORS, no API routes.
    This app is never exposed through the HTTPRoute (internal pod probes only).
    """
    _settings, instrumentator = _create_app_common()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        _logger.info("Studio mgmt API starting")
        yield
        _logger.info("Studio mgmt API shutting down")

    app = FastAPI(lifespan=_lifespan, docs_url=None, redoc_url=None)

    # Health check
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # Prometheus metrics
    instrumentator.instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)

    return app


def main() -> None:
    """CLI entry point — start the main authenticated server.

    Use K8S_STUDIO_HOST / K8S_STUDIO_PORT to override defaults.
    """
    settings = Settings()
    uvicorn.run(
        "k8s_stack_studio.main:create_app",
        host=settings.host,
        port=settings.port,
        factory=True,
        log_level=settings.log_level,
        lifespan="on",
        access_log=False,  # Callback query strings contain OAuth code/state.
    )


def mgmt() -> None:
    """CLI entry point — start the internal management server.

    Use K8S_STUDIO_HOST / K8S_STUDIO_MGMT_PORT to override defaults.
    """
    settings = Settings()
    uvicorn.run(
        "k8s_stack_studio.main:create_mgmt_app",
        host=settings.host,
        port=settings.mgmt_port,
        factory=True,
        log_level=settings.log_level,
    )
