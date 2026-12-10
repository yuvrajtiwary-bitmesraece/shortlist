# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Profile extraction (spec 3.4). Called by the web service only (service token).

It runs on the user's own Gemini key if they saved one (delta 2026-12-08), else on
Shortlist's key: counted in today's usage, but not blocked by the budget, since a new
user reads their first resume before they could add a key. If Google refuses the
user's key or it hits its daily limit, Shortlist's key reads it instead.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from .. import quota
from ..auth import ServicePrincipal
from ..deps import LLM, EmbedderDep
from ..llm import Generation, LLMError, LLMOverloaded, LLMRateLimited
from ..profile.extract import extract_profile, not_verbatim
from ..profile.schema import ProfileExtraction
from ..settings import Settings, get_settings
from .errors import overloaded

router = APIRouter()


class ExtractRequest(BaseModel):
    # Masked resume text: the web service removes contact details before calling.
    text: str = Field(min_length=1, max_length=40_000)
    # Whose resume it is, so their own Gemini key reads it if they saved one.
    user_id: UUID | None = None


class ExtractResponse(BaseModel):
    profile: ProfileExtraction
    not_verbatim: list[str]
    model: str


@router.post("/v1/profile/extract")
async def extract(
    body: ExtractRequest,
    _: ServicePrincipal,
    llm: LLM,
    embedder: EmbedderDep,
    settings: Annotated[Settings, Depends(get_settings)],
    request: Request,
) -> ExtractResponse:
    db = request.app.state.db
    own = await quota.saved_payer(db, settings, body.user_id, llm, embedder)

    async def read(payer: quota.Payer | None) -> Generation[ProfileExtraction]:
        reader = payer.llm if payer else quota.MeteredLLM(llm, db, quota.APP)
        return await extract_profile(reader, body.text)

    try:
        result = await quota.own_first(db, body.user_id, own, read)
    except LLMRateLimited as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, exc.message) from exc
    except LLMOverloaded as exc:
        raise overloaded() from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message) from exc
    return ExtractResponse(
        profile=result.value,
        not_verbatim=not_verbatim(result.value, body.text),
        model=result.model,
    )
