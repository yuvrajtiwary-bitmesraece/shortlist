"""Server-Timing header and per-request timing logs (spec 3.17)."""

import logging
import time
from collections.abc import Callable
from typing import Any

from django.db import connection
from django.http import HttpRequest, HttpResponseBase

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
