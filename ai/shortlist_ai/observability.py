# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Logs and errors (spec 3.18).

- Logs are JSON lines (structlog over the standard library's logging), each with the
  request id: Vercel's `x-vercel-id` when it's there, else a new one. The id also goes
  back in the `X-Request-Id` response header, so a user's report can be matched to the
  log. Log calls never include personal data; the code logs ids and counts only.
- Sentry runs only with SENTRY_DSN set. sentry-sdk 3 has no `send_default_pii`: its
  `data_collection` option replaces it, and here every category that could carry
  personal data is off (user, cookies, headers, bodies, query strings, model inputs
  and outputs, database values, local variables). Only the FastAPI integration is on:
  LangChain and Gemini calls are traced by Langfuse, with masking (tracing.py).
  `scrub` masks emails, phone numbers and links left in error messages.
"""

import logging
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from uuid import uuid4

import structlog

from .llm import KEY_TEXT
from .settings import Settings
from .tracing import EMAIL, LINK, PHONE

TRACES_SAMPLE_RATE = 0.1
_REQUEST_ID = re.compile(r"^[\w:.-]{1,128}$")
_configured = False

DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "gen_ai": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
}

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def configure_logging(level: str = "INFO") -> None:
    """JSON logs on stderr. Safe to call more than once."""
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                structlog.contextvars.merge_contextvars,
                structlog.stdlib.add_log_level,
                structlog.stdlib.add_logger_name,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
            ],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    # On the root logger, next to any handler already there (pytest's, for one).
    logging.getLogger().addHandler(handler)
    logging.getLogger("shortlist_ai").setLevel(level)
    # httpx logs every request URL at INFO; keep it (and Langfuse's exporter) quiet.
    for name in ("httpx", "httpcore", "langfuse"):
        logging.getLogger(name).setLevel(logging.WARNING)
    _configured = True


def request_id_from(headers: list[tuple[bytes, bytes]]) -> str:
    for key, value in headers:
        if key.lower() == b"x-vercel-id":
            text = value.decode("latin-1").strip()
            if _REQUEST_ID.match(text):
                return text
    return uuid4().hex


class RequestIdMiddleware:
    """Puts the request id in every log line of the request (and of tasks it starts,
    which copy the context) and in the `X-Request-Id` response header."""

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = request_id_from(scope.get("headers") or [])
        tokens = structlog.contextvars.bind_contextvars(request_id=request_id)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [*message.get("headers", []), (b"x-request-id", request_id.encode())]
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            structlog.contextvars.reset_contextvars(**tokens)


def mask_error_text(text: str) -> str:
    """Contact details, links, and anything shaped like a Gemini key: Google names a
    suspended key in its error message, and the error can travel as a cause."""
    text = KEY_TEXT.sub("[key]", text)
    return PHONE.sub("[phone]", LINK.sub("[link]", EMAIL.sub("[email]", text)))


def scrub(event: Any, _hint: Any) -> Any:
    """Last pass over every event (errors and transactions) before it leaves."""
    if not isinstance(event, dict):
        return event
    event.pop("user", None)
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "headers", "query_string", "env"):
            request.pop(key, None)
    if isinstance(event.get("logentry"), dict):
        for key in ("message", "formatted"):
            if isinstance(event["logentry"].get(key), str):
                event["logentry"][key] = mask_error_text(event["logentry"][key])
        event["logentry"].pop("params", None)
    for exc in (event.get("exception") or {}).get("values") or []:
        if isinstance(exc, dict) and isinstance(exc.get("value"), str):
            exc["value"] = mask_error_text(exc["value"])
    crumbs = event.get("breadcrumbs")
    values = crumbs.get("values") if isinstance(crumbs, dict) else crumbs
    for crumb in values or []:
        if isinstance(crumb, dict):
            if isinstance(crumb.get("message"), str):
                crumb["message"] = mask_error_text(crumb["message"])
            crumb.pop("data", None)
    return event


def sentry_options(settings: Settings) -> dict[str, Any]:
    """sentry_sdk.init's arguments. Logging: ERROR lines become events (a run that
    failed, a database that's down), INFO lines only breadcrumbs (scrubbed), and nothing
    goes to Sentry's separate Logs product, which sentry-sdk 3 turns on by default."""
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    if settings.sentry_dsn is None:
        raise ValueError("SENTRY_DSN isn't set")
    return {
        "dsn": settings.sentry_dsn.get_secret_value(),
        "release": settings.git_sha,
        "environment": settings.sentry_environment,
        "traces_sample_rate": TRACES_SAMPLE_RATE,
        "data_collection": DATA_COLLECTION,
        "auto_enabling_integrations": False,
        "integrations": [
            StarletteIntegration(),
            FastApiIntegration(),
            LoggingIntegration(
                level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO
            ),
        ],
        "before_send": scrub,
        "max_request_body_size": "never",
    }


def init_sentry(settings: Settings) -> bool:
    """Starts Sentry if SENTRY_DSN is set (once per process). True if it's on."""
    if settings.sentry_dsn is None:
        return False
    import sentry_sdk

    if not sentry_sdk.is_initialized():
        sentry_sdk.init(**sentry_options(settings))
    return True
