"""FastAPI entrypoint. Vercel imports `app` (pyproject.toml → [tool.vercel] entrypoint)."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import system
from .settings import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    # Interactive API docs only for local development, never on a deployed service.
    local = resolved.web_origin.startswith("http://localhost")
    app = FastAPI(
        title="Shortlist AI",
        version="0.1.0",
        docs_url="/docs" if local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if local else None,
    )
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: settings

    # Only the web site may call this service from a browser. Auth is a bearer token,
    # not a cookie, so credentials mode stays off.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[resolved.web_origin],
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        allow_credentials=False,
        max_age=600,
    )
    app.include_router(system.router)
    return app


app = create_app()
