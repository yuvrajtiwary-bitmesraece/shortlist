# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""AI failures as HTTP errors with a user-safe `detail` (web shows it as is)."""

from uuid import UUID

from fastapi import HTTPException, status

from .. import quota
from ..db import Database
from ..llm import LLMError, LLMKeyInvalid, LLMOverloaded, LLMRateLimited

# Google kept answering "overloaded". Web shows its own message for this code;
# it never shows a 5xx detail as such, in case one carries internals.
OVERLOADED = {"code": "overloaded"}


def overloaded() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, OVERLOADED)


async def ai_failure(db: Database, user_id: UUID, billing: str, exc: LLMError) -> HTTPException:
    """403: the user's own key was refused (and is now marked invalid). 429: a rate or
    daily limit (with the reset time for an own key). 503: Google is overloaded.
    502: anything else."""
    own = await quota.on_failure(db, user_id, billing, exc)
    if isinstance(exc, LLMKeyInvalid) and own:
        return HTTPException(status.HTTP_403_FORBIDDEN, own)
    if isinstance(exc, LLMRateLimited):
        return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, own or exc.message)
    if isinstance(exc, LLMOverloaded):
        return overloaded()
    return HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message)
