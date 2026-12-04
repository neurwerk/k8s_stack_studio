"""Authenticated catalog of client-approved downloads."""

from fastapi import APIRouter, Depends

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.lib.dependencies import get_settings, require_role
from k8s_stack_studio.models.downloads import DownloadEntry

router = APIRouter(
    prefix="/api/downloads", tags=["downloads"], dependencies=[Depends(require_role("studio-user"))]
)


@router.get("")
async def list_downloads(settings: Settings = Depends(get_settings)) -> dict[str, DownloadEntry]:
    """Return display text and links; the publisher handles the file request."""
    return settings.downloads
