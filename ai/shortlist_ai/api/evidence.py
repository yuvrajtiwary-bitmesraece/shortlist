"""Embeddings and hybrid search over a user's evidence (spec 3.4).

Service token only: the web service decides which user is asking. The browser never
calls these directly. Both run on Shortlist's key and are counted in today's usage;
the budget doesn't block them (evidence must be searchable for any run to work).
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from .. import quota
from ..auth import ServicePrincipal
from ..deps import DB, EmbedderDep
from ..embed import search as hybrid
from ..embed.store import embed_pending
from ..llm import LLMError, LLMOverloaded, LLMRateLimited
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
    code = (
        status.HTTP_429_TOO_MANY_REQUESTS
        if isinstance(exc, LLMRateLimited)
        else status.HTTP_502_BAD_GATEWAY
    )
    return HTTPException(code, exc.message)


@router.post("/v1/embed")
async def embed(
    body: EmbedRequest, _: ServicePrincipal, db: DB, embedder: EmbedderDep
) -> EmbedResponse:
    metered = quota.MeteredEmbedder(embedder, db, quota.APP)
    try:
        async with db.connection() as conn:
            count = await embed_pending(conn, metered, body.user_id, body.evidence_ids)
    except LLMError as exc:
        raise _ai_error(exc) from exc
    return EmbedResponse(embedded=count, model=embedder.model)


@router.post("/v1/evidence/search")
async def search(
    body: SearchRequest, _: ServicePrincipal, db: DB, embedder: EmbedderDep
) -> SearchResponse:
    queries = [q.strip()[:500] for q in body.queries]
    if not all(queries):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Empty query.")
    try:
        metered = quota.MeteredEmbedder(embedder, db, quota.APP)
        results = await hybrid.search(db, metered, body.user_id, queries, body.k)
    except LLMError as exc:
        raise _ai_error(exc) from exc
    return SearchResponse(results=[[SearchHit(**hit.__dict__) for hit in hits] for hits in results])
