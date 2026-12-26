# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Embed a user's pending evidence and store the vectors (spec 3.4)."""

import asyncio
import logging
import time
from uuid import UUID

from .. import sql
from ..db import Database, vector_literal
from ..llm import LLMError, LLMKeyInvalid
from .embedder import BATCH_SIZE, Embedder

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_CALL = 300  # a resume plus a GitHub import is well under this
# No new batch after this: it may have to wait out Google's per-minute limit, and web
# stops listening after 55 s. The page asks again while anything is pending.
ROUND_S = 8.0
CATCH_UP_S = 20.0


async def embed_pending(
    db: Database, embedder: Embedder, user_id: UUID, ids: list[UUID] | None = None
) -> int:
    """Embed active evidence that has no vector from the current model. Returns how many.

    Each batch is saved as soon as it's back, so what Google did answer is never asked
    for again: if a later batch is refused, the next call carries on from there.

    No database connection is held while Google answers (seconds, sometimes): the pool
    is small, and the read and the write each take one only for their statement."""
    async with db.connection() as conn:
        cursor = await conn.execute(
            sql.EVIDENCE_TO_EMBED,
            {"user_id": user_id, "model": embedder.model, "ids": ids, "limit": MAX_ITEMS_PER_CALL},
        )
        rows = await cursor.fetchall()
    started = time.monotonic()
    done = 0
    for start in range(0, len(rows), BATCH_SIZE):
        if done and time.monotonic() - started > ROUND_S:
            break
        batch = rows[start : start + BATCH_SIZE]
        try:
            vectors = await embedder.embed([row["text"] for row in batch], "document")
        except LLMKeyInvalid:
            raise  # the caller marks the key, whatever was saved before
        except LLMError:
            if not done:
                raise
            break
        async with db.connection() as conn:
            await conn.execute(
                sql.SET_EMBEDDINGS,
                {
                    "user_id": user_id,
                    "model": embedder.model,
                    "ids": [row["id"] for row in batch],
                    "embeddings": [vector_literal(v) for v in vectors],
                },
            )
        done += len(batch)
    return done


async def catch_up(db: Database, embedder: Embedder, user_id: UUID) -> None:
    """Before a run searches: embed what a limit left out when the profile was saved.
    Usually nothing is pending and this is one small query. It never fails a run
    (evidence without a vector is still found by its words), except for a key Google
    refuses, which the user has to hear about."""
    try:
        async with asyncio.timeout(CATCH_UP_S):
            await embed_pending(db, embedder, user_id)
    except LLMKeyInvalid:
        raise
    except (LLMError, TimeoutError) as exc:
        logger.info("evidence left without vectors: %s", type(exc).__name__)
