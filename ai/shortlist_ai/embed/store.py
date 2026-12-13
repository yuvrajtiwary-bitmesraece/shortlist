# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Embed a user's pending evidence and store the vectors (spec 3.4)."""

from uuid import UUID

from .. import sql
from ..db import Database, vector_literal
from .embedder import Embedder

MAX_ITEMS_PER_CALL = 300  # a resume plus a GitHub import is well under this


async def embed_pending(
    db: Database, embedder: Embedder, user_id: UUID, ids: list[UUID] | None = None
) -> int:
    """Embed active evidence that has no vector from the current model. Returns how many.

    No database connection is held while Google answers (seconds, sometimes): the pool
    is small, and the read and the write each take one only for their statement."""
    async with db.connection() as conn:
        cursor = await conn.execute(
            sql.EVIDENCE_TO_EMBED,
            {"user_id": user_id, "model": embedder.model, "ids": ids, "limit": MAX_ITEMS_PER_CALL},
        )
        rows = await cursor.fetchall()
    if not rows:
        return 0
    vectors = await embedder.embed([row["text"] for row in rows], "document")
    async with db.connection() as conn:
        await conn.execute(
            sql.SET_EMBEDDINGS,
            {
                "user_id": user_id,
                "model": embedder.model,
                "ids": [row["id"] for row in rows],
                "embeddings": [vector_literal(v) for v in vectors],
            },
        )
    return len(rows)
