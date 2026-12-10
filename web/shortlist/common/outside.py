# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One switch for every call to an outside service (spec 3.2 demo): while a demo
request runs, `guard()` raises before anything is sent. Each client calls it first."""

from contextvars import ContextVar, Token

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
