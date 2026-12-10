# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""FastAPI entrypoint. Vercel imports `app` (pyproject.toml → [tool.vercel] entrypoint)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import answers, evidence, followups, internal, jobs, outreach, profile, runs, system
from .db import Database
from .embed.embedder import get_embedder
from .llm import get_llm
from .observability import RequestIdMiddleware, configure_logging, init_sentry
from .settings import Settings, get_settings
from .storage import get_storage


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    if app.state.db is not None:
        await app.state.db.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging()
    init_sentry(resolved)
    # Interactive API docs only for local development, never on a deployed service.
    local = resolved.web_origin.startswith("http://localhost")
    app = FastAPI(
        title="Shortlist AI",
        version="1.0.0",
        docs_url="/docs" if local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if local else None,
        lifespan=_lifespan,
    )
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: settings

    # Shared clients. Heavy SDKs load on first use, not here.
    app.state.db = (
        Database(resolved.database_url.get_secret_value(), sslmode=resolved.database_sslmode)
        if resolved.database_url
        else None
    )
    app.state.llm = get_llm(resolved)
    app.state.embedder = get_embedder(resolved)
    app.state.storage = get_storage(resolved)

    # Only the web site may call this service from a browser. Auth is a bearer token,
    # not a cookie, so credentials mode stays off.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[resolved.web_origin],
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        expose_headers=["X-Request-Id"],
        allow_credentials=False,
        max_age=600,
    )
    # Added last, so it's the outermost: every response carries X-Request-Id.
    app.add_middleware(RequestIdMiddleware)
    app.include_router(system.router)
    app.include_router(profile.router)
    app.include_router(evidence.router)
    app.include_router(jobs.router)
    app.include_router(runs.router)
    app.include_router(answers.router)
    app.include_router(outreach.router)
    app.include_router(followups.router)
    app.include_router(internal.router)
    return app


app = create_app()
