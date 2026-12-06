"""Application answers (spec 3.8). Called by the web service only (service token).

Web saves what comes back. Until trials and the daily budget exist (Block 9), answers
are open only to accounts in web's ADMIN_EMAILS, like tailored resumes.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from ..auth import ServicePrincipal
from ..deps import DB, LLM, EmbedderDep
from ..jobs import store as job_store
from ..llm import LLMError, LLMRateLimited
from ..outreach import answers
from ..runs import store as run_store
from ..settings import Settings, get_settings

router = APIRouter()

NOT_YET = "Application answers are open to test accounts only for now."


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
    is_staff = await run_store.start_check(db, body.user_id, body.job_id)
    if is_staff is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    if settings.tailoring_admins_only and not is_staff:
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_YET)
    job = await job_store.job_for_user(db, body.job_id, body.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    try:
        found, generation = await answers.answer(
            db,
            llm,
            embedder,
            body.user_id,
            {"title": job.title, "company": job.company},
            body.questions,
        )
    except LLMRateLimited as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, exc.message) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message) from exc
    return {
        "answers": [a.to_dict() for a in found],
        "model": generation.model if generation else "",
    }
