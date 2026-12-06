"""Health and auth check endpoints."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ..auth import ServicePrincipal, UserPrincipal
from ..settings import Settings, get_settings

router = APIRouter()


@router.get("/health")
def health(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    return {"status": "ok", "llm_mode": settings.llm_mode, "version": settings.git_sha}


@router.get("/v1/me")
def me(principal: UserPrincipal) -> dict[str, str]:
    """Lets the browser confirm its token works end to end."""
    return {"user_id": principal.subject}


@router.get("/internal/ping")
def internal_ping(principal: ServicePrincipal) -> dict[str, str]:
    """Lets the web service confirm server-to-server auth works."""
    return {"caller": principal.subject}
