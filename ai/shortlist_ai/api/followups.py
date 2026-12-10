# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Follow-up messages (spec 3.11). Called by the web service only (service token), from
the daily follow-up task.

Web sends only an id and a first name per person: never an address or anything else
about them. LangGraph loads on the first call, not at start-up (spec 3.17).

The model writes it on the user's own Gemini key, or on Shortlist's key while today's
budget lasts; otherwise (or with a key that stopped working) it's the user's follow-up
template. A follow-up is always ready.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .. import quota
from ..auth import ServicePrincipal
from ..deps import DB, LLM, EmbedderDep
from ..outreach import followup
from ..settings import Settings, get_settings

router = APIRouter()


class PersonIn(BaseModel):
    id: UUID
    first_name: str = Field(default="", max_length=200)


class FollowupRequest(BaseModel):
    user_id: UUID
    job_id: UUID
    round: Literal[1, 2]
    people: list[PersonIn] = Field(min_length=1, max_length=followup.MAX_PEOPLE)


@router.post("/v1/followups/draft")
async def draft_followups(
    body: FollowupRequest,
    _service: ServicePrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    from ..graphs.followup import graph

    try:
        payer = await quota.for_request(
            db, settings, body.user_id, body.job_id, llm, embedder, calls=1
        )
        deps = graph.Deps(db=db, llm=payer.llm, web_origin=settings.web_origin)
    except quota.Refused as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise HTTPException(exc.status_code, exc.message) from exc
        deps = graph.Deps(db=db, llm=llm, web_origin=settings.web_origin, use_llm=False)
    found = [graph.Person(p.id, p.first_name) for p in body.people]
    try:
        return await graph.run(deps, body.user_id, body.job_id, body.round, found)
    except graph.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.") from exc
