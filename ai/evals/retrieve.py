# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evidence retrieval for the evals, in memory: the same two lists the database search
uses (vector top 20 and full-text top 20), fused with the same `rrf()`, top 3 per
requirement. The evals measure what the model does with its evidence, so they run
without a database; the SQL itself is covered by the integration tests.

Full text here is a plain term match (the query's words, the way `or_query` splits
them, ranked by how many an item contains), not Postgres' stemming and `ts_rank_cd`.
"""

import math
import re
from typing import Any
from uuid import UUID

from shortlist_ai.embed.embedder import Embedder
from shortlist_ai.embed.search import PER_LIST, or_query, rrf

_WORD = re.compile(r"[a-z0-9][a-z0-9+#.]*")


def _words(text: str) -> set[str]:
    return {w.rstrip(".") for w in _WORD.findall(text.lower())}


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class Retriever:
    """One candidate's evidence, embedded once."""

    def __init__(self, embedder: Embedder, evidence: list[dict[str, Any]]) -> None:
        self._embedder = embedder
        self._evidence = evidence
        self._vectors: list[list[float]] | None = None

    async def _document_vectors(self) -> list[list[float]]:
        if self._vectors is None:
            texts = [e["text"] for e in self._evidence]
            self._vectors = await self._embedder.embed(texts, "document")
        return self._vectors

    async def search(self, queries: list[str], top: int = 3) -> list[list[dict[str, Any]]]:
        """Per query, the graph's evidence shape: {id, text, source_ref, score}."""
        if not queries:
            return []
        documents = await self._document_vectors()
        embedded = await self._embedder.embed(queries, "query")
        return [self._one(q, v, documents, top) for q, v in zip(queries, embedded, strict=True)]

    def _one(
        self, query: str, vector: list[float], documents: list[list[float]], top: int
    ) -> list[dict[str, Any]]:
        n = len(self._evidence)
        by_vector = sorted(range(n), key=lambda i: -_cosine(vector, documents[i]))[:PER_LIST]
        terms = {w.lower() for w in or_query(query).split(" or ") if w}
        matches = [(len(terms & _words(self._evidence[i]["text"])), i) for i in range(n)]
        by_text = [i for count, i in sorted(matches, key=lambda m: (-m[0], m[1])) if count]
        by_text = by_text[:PER_LIST]
        rows = []
        for i in sorted(set(by_vector) | set(by_text)):
            item = self._evidence[i]
            rows.append(
                {
                    "id": UUID(item["id"]),
                    "text": item["text"],
                    "source": "resume_bullet",
                    "source_ref": item["source_ref"],
                    "url": "",
                    "vector_rank": by_vector.index(i) + 1 if i in by_vector else None,
                    "text_rank": by_text.index(i) + 1 if i in by_text else None,
                }
            )
        return [
            {"id": str(h.id), "text": h.text, "source_ref": h.source_ref, "score": h.score}
            for h in rrf(rows, top=top)
        ]
