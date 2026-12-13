# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One switch for every call to an outside service (spec 3.2 demo): while a demo
request runs, `guard()` raises before anything is sent. Each client calls it first.

`client()` is the one HTTP client for those calls (Exa, GitHub, Gemini, Google's DNS),
made on first use and kept for the instance: a warm function reuses its connections
instead of a TLS handshake per call (a people search asks Exa five things at once), and
the CA bundle, about 15 ms of CPU to load, is read once. httpx clients are safe to share
between threads."""

import functools
import ssl
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING

# httpx is imported where it's used: a request that calls nobody outside doesn't pay
# for loading it when a new instance starts.
if TYPE_CHECKING:
    import httpx

_DEMO: ContextVar[bool] = ContextVar("shortlist_demo_request", default=False)


class DemoBlocked(Exception):
    """An outside call was attempted during a demo request."""


def block() -> Token[bool]:
    return _DEMO.set(True)


def unblock(token: Token[bool]) -> None:
    _DEMO.reset(token)


def blocked() -> bool:
    return _DEMO.get()


def guard(what: str) -> None:
    if _DEMO.get():
        raise DemoBlocked(what)


@functools.cache
def ssl_context() -> ssl.SSLContext:
    import httpx

    return httpx.create_ssl_context()


@functools.cache
def client() -> "httpx.Client":
    import httpx

    # A connection idle for 20 s is dropped, so one that sat in a frozen instance is
    # never tried again.
    return httpx.Client(verify=ssl_context(), limits=httpx.Limits(keepalive_expiry=20))
