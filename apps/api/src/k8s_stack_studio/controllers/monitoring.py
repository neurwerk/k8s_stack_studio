"""Read-only operational overview for platform administrators."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from k8s_stack_studio.lib.auth import StudioPrincipal
from k8s_stack_studio.lib.dependencies import get_current_principal, get_monitoring, require_role
from k8s_stack_studio.lib.monitoring import Monitoring, MonitoringUnavailableError
from k8s_stack_studio.models.monitoring import MonitoringQuery, Overview

router = APIRouter(
    prefix="/api/monitoring",
    tags=["monitoring"],
    dependencies=[Depends(require_role("platform-admin"))],
)


@router.get("")
async def overview(
    query: Annotated[MonitoringQuery, Query()],
    response: Response,
    principal: StudioPrincipal = Depends(get_current_principal),
    reader: Monitoring = Depends(get_monitoring),
) -> Overview:
    """Keep billing permissions separate from access to operational metrics."""
    response.headers["Cache-Control"] = "no-store"
    try:
        data = await reader.overview(query.window)
    except MonitoringUnavailableError as exc:
        raise HTTPException(503, "Monitoring unavailable") from exc
    if "langfuse-admin" in principal.roles:
        return data.model_copy(update={"electricity": reader.config.electricity})
    return data
