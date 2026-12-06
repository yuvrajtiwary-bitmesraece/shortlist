"""AI failures as HTTP errors with a user-safe `detail` (web shows it as is)."""

from uuid import UUID

from fastapi import HTTPException, status

from .. import quota
from ..db import Database
from ..llm import LLMError, LLMKeyInvalid, LLMRateLimited


async def ai_failure(db: Database, user_id: UUID, billing: str, exc: LLMError) -> HTTPException:
    """403: the user's own key was refused (and is now marked invalid). 429: a rate or
    daily limit (with the reset time for an own key). 502: anything else."""
    own = await quota.on_failure(db, user_id, billing, exc)
    if isinstance(exc, LLMKeyInvalid) and own:
        return HTTPException(status.HTTP_403_FORBIDDEN, own)
    if isinstance(exc, LLMRateLimited):
        return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, own or exc.message)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message)
