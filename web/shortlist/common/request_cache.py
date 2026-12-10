# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Rows read once per web request: the job page's cards each asked for the same profile
and approved resume (five and four times). The middleware gives each request its own
store and drops it at the end; outside a request (tasks, the shell, a test calling a
service directly) nothing is kept, so a read there is always fresh.

Inside a request, code that changes one of these rows with .update() must call
`forget` before reading it again."""

from collections.abc import Callable, Hashable
from contextvars import ContextVar
from typing import Any

from django.http import HttpRequest, HttpResponseBase

_store: ContextVar[dict[Hashable, Any] | None] = ContextVar("request_cache", default=None)


def get_or_make[T](key: Hashable, make: Callable[[], T]) -> T:
    store = _store.get()
    if store is None:
        return make()
    if key not in store:
        store[key] = make()
    return store[key]


def forget(key: Hashable) -> None:
    store = _store.get()
    if store is not None:
        store.pop(key, None)


class RequestCacheMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        token = _store.set({})
        try:
            return self.get_response(request)
        finally:
            _store.reset(token)
