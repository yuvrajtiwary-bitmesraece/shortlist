# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Text embeddings (spec 3.4): gemini-embedding-2 at 768 dimensions.

Verified 2026-12-06 (docs/spec-deltas.md):
- gemini-embedding-2 has no task_type. Retrieval quality comes from prefixes instead:
  documents "title: none | text: …", queries "task: search result | query: …".
- A list of strings is embedded as ONE aggregated vector. Each text must be its own
  Content to get one vector per text.

Google counts every text as one request (AI Studio, 2026-12-26: the busiest minute shows
40 for one resume's batch), against 100 a minute and 1,000 a day on the free tier. So a
batch is half a minute's worth, a per-minute limit is waited out, and a used-up day is
remembered instead of asked about again.
"""

import asyncio
import hashlib
import logging
import math
import re
import weakref
from typing import Any, Literal, Protocol

from ..llm import (
    MIN_ATTEMPT_S,
    Backoff,
    LLMError,
    LLMKeyInvalid,
    LLMOverloaded,
    LLMRateLimited,
    RateLimitHit,
    TransientError,
    daily_quota_hit,
    google_reason,
    key_rejected,
    key_tag,
    mark_spent,
    network_errors,
    retry_delay_seconds,
    spent_today,
)
from ..settings import Settings

logger = logging.getLogger(__name__)

Kind = Literal["document", "query"]

BATCH_SIZE = 50  # texts in one call; a full 100 needs a minute nobody else has touched
# Searching can do without vectors (search.py goes by words then), so a search waits less
# than evidence being indexed does.
QUERY_BUDGET_S = 20.0


def with_prefix(text: str, kind: Kind) -> str:
    if kind == "query":
        return f"task: search result | query: {text}"
    return f"title: none | text: {text}"


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]: ...


class FakeEmbedder:
    """Deterministic bag-of-words vectors: texts sharing words are close. Enough to test
    the whole pipeline (storage, HNSW, fusion) without a network call."""

    def __init__(self, dim: int = 768, model: str = "fake-embedding") -> None:
        self.dim = dim
        self.model = model
        self.calls: list[tuple[list[str], Kind]] = []

    def vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in re.findall(r"[a-z0-9+#]+", text.lower()):
            digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
        self.calls.append((list(texts), kind))
        return [self.vector(t) for t in texts]


class GeminiEmbedder:
    def __init__(self, settings: Settings, api_key: str) -> None:
        self.model = settings.gemini_embed_model
        self._dim = settings.embed_dim
        self._api_key = api_key
        self._key = key_tag(api_key)
        self._timeout_ms = settings.llm_call_timeout_s * 1000
        self._budget_s = settings.llm_retry_budget_s
        # One client per event loop, kept: building one costs ~40 ms of CPU (two HTTP
        # clients and their CA bundle), and a kept one reuses its TLS connection to
        # Google. Its connections belong to the loop that opened them.
        self._clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any] = (
            weakref.WeakKeyDictionary()
        )

    def _client(self) -> Any:
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            from google import genai  # heavy: import lazily
            from google.genai import types

            client = self._clients[loop] = genai.Client(
                api_key=self._api_key, http_options=types.HttpOptions(timeout=self._timeout_ms)
            )
        return client

    async def _embed_batch(self, client: Any, texts: list[str], kind: Kind) -> list[list[float]]:
        from google.genai import errors, types

        contents = [types.Content(parts=[types.Part(text=with_prefix(t, kind))]) for t in texts]
        try:
            response = await client.aio.models.embed_content(
                model=self.model,
                contents=contents,
                config=types.EmbedContentConfig(output_dimensionality=self._dim),
            )
        except errors.ClientError as exc:
            if exc.code == 429:
                raise RateLimitHit(retry_delay_seconds(exc), daily=daily_quota_hit(exc)) from exc
            if exc.code in (401, 403) or (exc.code == 400 and key_rejected(exc)):
                logger.warning("embed key refused model=%s %s", self.model, google_reason(exc))
                raise LLMKeyInvalid() from exc
            logger.warning("embed request refused model=%s %s", self.model, google_reason(exc))
            raise LLMError() from exc
        except errors.ServerError as exc:  # 5xx, such as "model is overloaded"
            raise TransientError(google_reason(exc)) from exc
        except network_errors() as exc:  # the connection failed, not Google's answer
            raise TransientError(f"connection: {type(exc).__name__}") from exc
        vectors = [list(e.values or []) for e in response.embeddings or []]
        if len(vectors) != len(texts) or any(len(v) != self._dim for v in vectors):
            # Guards the "one aggregated vector" trap and dimension mistakes.
            raise RuntimeError(f"expected {len(texts)} vectors of {self._dim}, got {len(vectors)}")
        return vectors

    async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
        if spent_today(self._key, self.model):
            raise LLMRateLimited(daily=True)
        client = self._client()
        budget = min(self._budget_s, QUERY_BUDGET_S) if kind == "query" else self._budget_s
        backoff = Backoff(budget)  # shared by every batch of this call
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            batch = texts[start : start + BATCH_SIZE]
            while True:
                try:
                    # Each attempt ends with the budget too, or one that hangs would
                    # run on to the SDK's own, longer timeout.
                    vectors += await asyncio.wait_for(
                        self._embed_batch(client, batch, kind),
                        timeout=max(backoff.remaining(), MIN_ATTEMPT_S),
                    )
                    break
                except RateLimitHit as hit:
                    logger.info("embed rate limited retry_after=%s daily=%s",
                                hit.retry_after_s, hit.daily)  # fmt: skip
                    if hit.daily:
                        mark_spent(self._key, self.model)
                    if hit.daily or not await backoff.wait_out(hit.retry_after_s):
                        raise LLMRateLimited(daily=hit.daily) from hit
                except (TransientError, TimeoutError) as exc:
                    reason = str(exc) or "no answer in time"
                    logger.info("embed transient error model=%s: %s", self.model, reason)
                    if not await backoff.wait():
                        raise LLMOverloaded() from exc
        return vectors


def get_embedder(settings: Settings) -> Embedder:
    if settings.llm_mode == "fake":
        return FakeEmbedder(settings.embed_dim)
    if settings.gemini_api_key is None:
        raise RuntimeError("LLM_MODE=real needs GEMINI_API_KEY.")
    return GeminiEmbedder(settings, settings.gemini_api_key.get_secret_value())
