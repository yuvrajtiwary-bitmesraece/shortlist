# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Application answers (spec 3.8). Called by the web service only (service token).

Web saves what comes back. Answers don't use a trial run: they use the user's own
Gemini key if they saved one, otherwise Shortlist's key inside today's budget.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from .. import quota
from ..auth import ServicePrincipal
from ..deps import DB, LLM, EmbedderDep
from ..jobs import store as job_store
from ..llm import LLMError
from ..outreach import answers
from ..settings import Settings, get_settings
from .errors import ai_failure

router = APIRouter()


class AnswersRequest(BaseModel):
    user_id: UUID
    job_id: UUID
    questions: list[str] = Field(min_length=1, max_length=answers.MAX_QUESTIONS)

    @field_validator("questions")
    @classmethod
    def _questions(cls, value: list[str]) -> list[str]:
        limit = answers.MAX_QUESTION_CHARS
        if any(len(q) > limit for q in value):
            raise ValueError(f"Each question can be at most {limit} characters.")
        cleaned = answers.clean_questions(value)
        if not cleaned:
            raise ValueError("Paste at least one question.")
        return cleaned


@router.post("/v1/answers")
async def answer_questions(
    body: AnswersRequest,
    _service: ServicePrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    try:
        payer = await quota.for_request(
            db, settings, body.user_id, body.job_id, llm, embedder, calls=1, embeds=1
        )
    except quota.Refused as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    job = await job_store.job_for_user(db, body.job_id, body.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    try:
        found, generation = await answers.answer(
            db,
            payer.llm,
            payer.embedder,
            body.user_id,
            {
                "title": job.title,
                "company": job.company,
                "description": job.description,
                "parsed": job.parsed,
            },
            body.questions,
        )
    except LLMError as exc:
        raise await ai_failure(db, body.user_id, payer.billing, exc) from exc
    return {
        "answers": [a.to_dict() for a in found],
        "model": generation.model if generation else "",
    }
