# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Health and auth check endpoints."""

import asyncio
import importlib
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ..auth import ServicePrincipal, UserPrincipal
from ..settings import Settings, get_settings

router = APIRouter()


# What a run imports on first use (about 1.4 s on a cold instance, measured 2026-12-09).
WARM_MODULES = (
    "shortlist_ai.graphs.application.graph",
    "langchain_google_genai",
    "langgraph.checkpoint.postgres.aio",
)


def _warm() -> None:
    for name in WARM_MODULES:
        importlib.import_module(name)


@router.get("/health")
async def health(
    settings: Annotated[Settings, Depends(get_settings)], warm: bool = False
) -> dict[str, Any]:
    """`warm=1`: the job page asks while "Check my fit" is on screen, so a cold instance
    has loaded what a run needs before the click. Imports happen once per instance."""
    if warm:
        await asyncio.to_thread(_warm)
    return {"status": "ok", "llm_mode": settings.llm_mode, "version": settings.git_sha}


@router.get("/v1/me")
def me(principal: UserPrincipal) -> dict[str, str]:
    """Lets the browser confirm its token works end to end."""
    return {"user_id": principal.subject}


@router.get("/internal/ping")
def internal_ping(principal: ServicePrincipal) -> dict[str, str]:
    """Lets the web service confirm server-to-server auth works."""
    return {"caller": principal.subject}
