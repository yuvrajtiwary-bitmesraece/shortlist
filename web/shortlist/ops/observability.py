# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Logs and errors (spec 3.18).

- Logs are JSON lines (the standard library's logging and json), each with the
  request id: Vercel's `x-vercel-id` when it's there, else a new one. The id also goes
  back in the `X-Request-Id` response header, so a user's report can be matched to the
  log. Log calls never include personal data: the code logs ids, routes and counts.
- Sentry runs only with SENTRY_DSN set. sentry-sdk 3 has no `send_default_pii`: its
  `data_collection` option replaces it, and here every category that could carry
  personal data is off (user, cookies, headers, bodies, query strings, database
  values, local variables). Only the Django integration is on, so outgoing calls (with
  provider keys in them) aren't recorded. `scrub` masks emails, phone numbers and share
  links left in messages and URLs.

This module is imported by the settings, so it must not import Django models.
"""

import json
import logging
import re
from collections.abc import Callable
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from django.http import HttpRequest, HttpResponseBase

TRACES_SAMPLE_RATE = 0.1
_REQUEST_ID = re.compile(r"^[\w:.-]{1,128}$")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 9 to 15 digits with spaces, dots, dashes or brackets between; not a date or a decimal.
PHONE = re.compile(r"(?<!\w)(?<!\d[.:])\+?\d(?:[\s().-]*\d){8,14}(?!\w|[.:]\d)")
SHARE_LINK = re.compile(r"/r/[\w-]{6,}")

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


# What every log line of the current request carries (the request id).
_CONTEXT: ContextVar[dict[str, str] | None] = ContextVar("shortlist_log_context", default=None)


def bind(**values: str) -> Token[dict[str, str] | None]:
    """Add `values` to every log line until `unbind(token)`."""
    return _CONTEXT.set({**(_CONTEXT.get() or {}), **values})


def unbind(token: Token[dict[str, str] | None]) -> None:
    _CONTEXT.reset(token)


def bound() -> dict[str, str]:
    return dict(_CONTEXT.get() or {})


class JsonFormatter(logging.Formatter):
    """One JSON object per line: the bound values (request id), then event, level,
    logger and an ISO UTC timestamp, and the traceback when there is one."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            **(_CONTEXT.get() or {}),
            "event": record.getMessage(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat()
            .replace("+00:00", "Z"),
        }
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            line["stack"] = self.formatStack(record.stack_info)
        return json.dumps(line, default=str)


def json_formatter() -> logging.Formatter:
    """The LOGGING formatter: one JSON object per line, with the request id."""
    return JsonFormatter()


def request_id_from(header: str) -> str:
    text = (header or "").strip()
    return text if _REQUEST_ID.match(text) else uuid4().hex


class RequestIdMiddleware:
    """Puts the request id in every log line of the request and in `X-Request-Id`."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        request_id = request_id_from(request.headers.get("x-vercel-id", ""))
        token = bind(request_id=request_id)
        try:
            response = self.get_response(request)
        finally:
            unbind(token)
        response["X-Request-Id"] = request_id
        return response


# Anything shaped like a Gemini key: Google names a suspended key in its error message.
GEMINI_KEY = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|AQ\.[0-9A-Za-z_.\-]{20,}")


def mask_text(text: str) -> str:
    text = GEMINI_KEY.sub("[key]", SHARE_LINK.sub("/r/[token]", text))
    return PHONE.sub("[phone]", EMAIL.sub("[email]", text))


def scrub(event: Any, _hint: Any) -> Any:
    """Last pass over every event (errors and transactions) before it leaves."""
    if not isinstance(event, dict):
        return event
    event.pop("user", None)
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "headers", "query_string", "env"):
            request.pop(key, None)
        if isinstance(request.get("url"), str):
            request["url"] = mask_text(request["url"])
    if isinstance(event.get("transaction"), str):
        event["transaction"] = mask_text(event["transaction"])
    if isinstance(event.get("logentry"), dict):
        for key in ("message", "formatted"):
            if isinstance(event["logentry"].get(key), str):
                event["logentry"][key] = mask_text(event["logentry"][key])
        event["logentry"].pop("params", None)
    for exc in (event.get("exception") or {}).get("values") or []:
        if isinstance(exc, dict) and isinstance(exc.get("value"), str):
            exc["value"] = mask_text(exc["value"])
    crumbs = event.get("breadcrumbs")
    values = crumbs.get("values") if isinstance(crumbs, dict) else crumbs
    for crumb in values or []:
        if isinstance(crumb, dict):
            if isinstance(crumb.get("message"), str):
                crumb["message"] = mask_text(crumb["message"])
            crumb.pop("data", None)
    return event


def sentry_options(dsn: str, *, release: str, environment: str) -> dict[str, Any]:
    """sentry_sdk.init's arguments. Logging: ERROR lines become events (a poison Kafka
    message, an unreachable broker), INFO lines only breadcrumbs (scrubbed), and nothing
    goes to Sentry's separate Logs product, which sentry-sdk 3 turns on by default."""
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    return {
        "dsn": dsn,
        "release": release,
        "environment": environment,
        "traces_sample_rate": TRACES_SAMPLE_RATE,
        "data_collection": DATA_COLLECTION,
        "auto_enabling_integrations": False,
        "integrations": [
            DjangoIntegration(),
            LoggingIntegration(
                level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO
            ),
        ],
        "before_send": scrub,
        "max_request_body_size": "never",
    }


def init_sentry(dsn: str, *, release: str, environment: str) -> bool:
    """Starts Sentry if a DSN is set (once per process). True if it's on."""
    if not dsn:
        return False
    import sentry_sdk

    if not sentry_sdk.is_initialized():
        sentry_sdk.init(**sentry_options(dsn, release=release, environment=environment))
    return True
