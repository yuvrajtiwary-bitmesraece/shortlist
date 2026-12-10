# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Server-Timing header and per-request timing logs (spec 3.17)."""

import logging
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import connection
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import resolve_url
from django_htmx.http import HttpResponseClientRedirect

logger = logging.getLogger("shortlist.requests")


class _QueryTimer:
    """A database execute wrapper that counts queries and adds up their time."""

    def __init__(self) -> None:
        self.count = 0
        self.seconds = 0.0

    def __call__(
        self, execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        start = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.count += 1
            self.seconds += time.perf_counter() - start


class ServerTimingMiddleware:
    """Adds `Server-Timing: db;dur=…, total;dur=…` so the browser's dev tools show where
    server time went, and logs the same numbers. Logs the URL pattern, not the path,
    so ids and share tokens never reach the logs."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        timer = _QueryTimer()
        start = time.perf_counter()
        with connection.execute_wrapper(timer):
            response = self.get_response(request)
        total_ms = (time.perf_counter() - start) * 1000
        db_ms = timer.seconds * 1000

        response["Server-Timing"] = (
            f'db;dur={db_ms:.1f};desc="{timer.count} queries", total;dur={total_ms:.1f}'
        )
        match = getattr(request, "resolver_match", None)
        logger.info(
            "%s %s %s total=%.1fms db=%.1fms queries=%d",
            request.method,
            match.route if match else "-",
            response.status_code,
            total_ms,
            db_ms,
            timer.count,
        )
        return response


# Browser features no page here uses, turned off for every page and anything framed
# in it (security audit, 2026-12-09). Notifications and the clipboard aren't policy
# features, so Web Push and "Copy" keep working.
PERMISSIONS_POLICY = (
    "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), hid=(), "
    "bluetooth=(), display-capture=(), browsing-topics=()"
)


class PermissionsPolicyMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        return response


# Where a page's speculation rules are (ops/views.py SPECULATION_RULES). A header, not
# a <script type="speculationrules">, because the CSP allows no inline scripts.
SPECULATION_RULES_HEADER = '"/speculation-rules.json"'


class SpeculationRulesMiddleware:
    """Names the speculation rules on full HTML pages; HTMX parts and files don't need
    them."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        page = response.get("Content-Type", "").startswith("text/html")
        if page and "HX-Request" not in request.headers:
            response.headers.setdefault("Speculation-Rules", SPECULATION_RULES_HEADER)
        return response


class HtmxLoginRedirectMiddleware:
    """A signed-out HTMX request gets a full-page trip to the sign-in page. Without this,
    login_required's 302 is followed by the browser and the whole sign-in page is drawn
    inside a card, and a poller keeps getting 200s forever. `next` is the page the user
    was on (HX-Current-URL), not the fragment's URL. Goes after HtmxMiddleware."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        htmx = getattr(request, "htmx", None)
        if not htmx or response.status_code not in (301, 302):
            return response
        login = resolve_url(settings.LOGIN_URL)
        location = response.get("Location", "")
        if urlsplit(location).path != login:
            return response
        page = htmx.current_url_abs_path or "/"
        return HttpResponseClientRedirect(f"{login}?{urlencode({'next': page})}")
