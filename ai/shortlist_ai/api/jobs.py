# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Job parsing (spec 3.5). Called by the web service only (service token).

Returns the parsed job (parsed once, then cached on the job for everyone) and this
user's deal-breakers, computed fresh from their profile each time.

Parsing doesn't use a trial run (spec 3.5): it uses the user's own Gemini key if they
saved one, otherwise Shortlist's key inside today's budget (web limits it to 10 parses
per user per day).
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from .. import quota
from ..auth import ServicePrincipal
from ..deps import DB, LLM, EmbedderDep
from ..jobs import store
from ..jobs.knockouts import knockouts
from ..llm import LLMError
from ..settings import Settings, get_settings
from .errors import ai_failure

router = APIRouter()


class ParseRequest(BaseModel):
    job_id: UUID
    user_id: UUID


@router.post("/v1/jobs/parse")
async def parse(
    body: ParseRequest,
    _service: ServicePrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    job = await store.job_for_user(db, body.job_id, body.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    billing = ""
    try:
        if job.parsed is None:  # a cached parse needs no model, so nobody pays
            payer = await quota.for_request(
                db, settings, body.user_id, body.job_id, llm, embedder, calls=1
            )
            billing, llm = payer.billing, payer.llm
        parsed, cached, model = await store.ensure_parsed(db, llm, job)
    except quota.Refused as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    except LLMError as exc:
        raise await ai_failure(db, body.user_id, billing, exc) from exc
    facts, _ = await store.profile_facts(db, body.user_id)
    return {
        "parsed": parsed.model_dump(mode="json"),
        "parsed_model": model,
        "cached": cached,
        "knockouts": [k.to_dict() for k in knockouts(parsed, facts)],
    }
