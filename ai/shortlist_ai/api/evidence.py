# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Embeddings and hybrid search over a user's evidence (spec 3.4).

Service token only: the web service decides which user is asking. The browser never
calls these directly. Both run on the user's own Gemini key if they saved one (delta
2026-12-08; same embedding model, so the vectors stay comparable), else on Shortlist's
key: counted in today's usage, but not blocked by the budget (evidence must be
searchable for any run to work). If Google refuses the user's key, Shortlist's key steps
in.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .. import quota
from ..auth import ServicePrincipal
from ..deps import DB, LLM, EmbedderDep
from ..embed import search as hybrid
from ..embed.embedder import Embedder
from ..embed.store import embed_pending
from ..llm import LLMError, LLMOverloaded, LLMRateLimited
from ..settings import Settings, get_settings
from .errors import overloaded

router = APIRouter()


class EmbedRequest(BaseModel):
    user_id: UUID
    evidence_ids: list[UUID] | None = Field(default=None, max_length=500)


class EmbedResponse(BaseModel):
    embedded: int
    model: str


class SearchRequest(BaseModel):
    user_id: UUID
    queries: list[str] = Field(min_length=1, max_length=40)
    k: int = Field(default=3, ge=1, le=10)


class SearchHit(BaseModel):
    id: UUID
    text: str
    source: str
    source_ref: str
    url: str
    score: float
    vector_rank: int | None
    text_rank: int | None


class SearchResponse(BaseModel):
    results: list[list[SearchHit]]


def _ai_error(exc: LLMError) -> HTTPException:
    if isinstance(exc, LLMOverloaded):
        return overloaded()
    if isinstance(exc, LLMRateLimited):
        message = exc.message  # an own key's says which limit (quota.own_first)
        if exc.daily and message == LLMRateLimited.message:
            message = quota.embeds_used(quota.reset_label(datetime.now(quota.PACIFIC)))
        return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, message)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message)


SettingsDep = Annotated[Settings, Depends(get_settings)]


def _embedder(payer: quota.Payer | None, db: DB, embedder: Embedder) -> Embedder:
    return payer.embedder if payer else quota.MeteredEmbedder(embedder, db, quota.APP)


@router.post("/v1/embed")
async def embed(
    body: EmbedRequest,
    _: ServicePrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    settings: SettingsDep,
) -> EmbedResponse:
    own = await quota.saved_payer(db, settings, body.user_id, llm, embedder)

    async def run(payer: quota.Payer | None) -> int:
        return await embed_pending(
            db, _embedder(payer, db, embedder), body.user_id, body.evidence_ids
        )

    try:
        count = await quota.own_first(db, body.user_id, own, run)
    except LLMError as exc:
        raise _ai_error(exc) from exc
    return EmbedResponse(embedded=count, model=embedder.model)


@router.post("/v1/evidence/search")
async def search(
    body: SearchRequest,
    _: ServicePrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    settings: SettingsDep,
) -> SearchResponse:
    queries = [q.strip()[:500] for q in body.queries]
    if not all(queries):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Empty query.")
    own = await quota.saved_payer(db, settings, body.user_id, llm, embedder)

    async def run(payer: quota.Payer | None) -> list[list[hybrid.Hit]]:
        return await hybrid.search(
            db, _embedder(payer, db, embedder), body.user_id, queries, body.k
        )

    try:
        results = await quota.own_first(db, body.user_id, own, run)
    except LLMError as exc:
        raise _ai_error(exc) from exc
    return SearchResponse(results=[[SearchHit(**hit.__dict__) for hit in hits] for hits in results])
