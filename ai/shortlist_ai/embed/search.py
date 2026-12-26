# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Hybrid evidence search (spec 3.4): vector top 20 + full-text top 20, fused with
reciprocal rank fusion (k = 60), top 3 per query. Scoped to one user; archived items
never match. All queries run concurrently.

When Google won't embed the queries (its free limit is used up, or it's overloaded), the
search goes by words alone instead of failing.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from .. import sql
from ..db import Database, vector_literal
from ..llm import LLMError, LLMKeyInvalid
from .embedder import Embedder

logger = logging.getLogger(__name__)

RRF_K = 60
PER_LIST = 20
MAX_QUERY_TERMS = 30
WORDS_EXTRA = 2  # more hits per query when only words rank them, which they do less well


@dataclass(frozen=True)
class Hit:
    id: UUID
    text: str
    source: str
    source_ref: str
    url: str
    score: float
    vector_rank: int | None
    text_rank: int | None


def or_query(text: str) -> str:
    """websearch_to_tsquery ANDs every word, so a requirement sentence would only match
    evidence containing all of its words. Joining the words with "or" lets any shared
    term match; ts_rank_cd still ranks items covering more terms higher. Websearch
    operators in the input (quotes, a leading "-") are dropped on purpose."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9+#.]*", text)[:MAX_QUERY_TERMS]
    return " or ".join(w.rstrip(".") for w in words if w.rstrip(".").lower() != "or")


def rrf(rows: list[dict[str, Any]], k: int = RRF_K, top: int = 3) -> list[Hit]:
    """Reciprocal rank fusion: score = Σ 1 / (k + rank) over the lists an item is in.
    Ties go to the better vector rank, then the better text rank, then the id."""
    hits = []
    for row in rows:
        v, t = row["vector_rank"], row["text_rank"]
        score = (1 / (k + v) if v else 0.0) + (1 / (k + t) if t else 0.0)
        hits.append(
            Hit(
                id=row["id"],
                text=row["text"],
                source=row["source"],
                source_ref=row["source_ref"],
                url=row["url"],
                score=score,
                vector_rank=v,
                text_rank=t,
            )
        )
    hits.sort(key=lambda h: (-h.score, h.vector_rank or 10**6, h.text_rank or 10**6, str(h.id)))
    return hits[:top]


async def _search_one(
    db: Database, user_id: UUID, query: str, embedding: list[float], top: int
) -> list[Hit]:
    async with db.connection() as conn, conn.transaction():
        await conn.execute(sql.ITERATIVE_SCAN)
        cursor = await conn.execute(
            sql.HYBRID_CANDIDATES,
            {
                "user_id": user_id,
                "embedding": vector_literal(embedding),
                "text_query": or_query(query),
                "per_list": PER_LIST,
            },
        )
        rows = await cursor.fetchall()
    return rrf(rows, top=top)


async def _search_words(db: Database, user_id: UUID, query: str, top: int) -> list[Hit]:
    async with db.connection() as conn:
        cursor = await conn.execute(
            sql.WORD_CANDIDATES,
            {"user_id": user_id, "text_query": or_query(query), "per_list": PER_LIST},
        )
        rows = await cursor.fetchall()
    return rrf(rows, top=top)


async def search(
    db: Database,
    embedder: Embedder,
    user_id: UUID,
    queries: list[str],
    top: int = 3,
    by_words: Callable[[], None] | None = None,
) -> list[list[Hit]]:
    """Top evidence per query, in query order. One embedding call for all queries.
    `by_words` is told when the search had to do without vectors."""
    if not queries:
        return []
    try:
        embeddings = await embedder.embed(queries, "query")
    except LLMKeyInvalid:
        raise  # the user has to add their key again; nothing else would tell them
    except LLMError as exc:
        logger.warning("searching by words only: %s", type(exc).__name__)
        if by_words is not None:
            by_words()
        words = (_search_words(db, user_id, q, top + WORDS_EXTRA) for q in queries)
        return list(await asyncio.gather(*words))
    return list(
        await asyncio.gather(
            *(_search_one(db, user_id, q, e, top) for q, e in zip(queries, embeddings, strict=True))
        )
    )
