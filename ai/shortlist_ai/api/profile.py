"""Profile extraction (spec 3.4). Called by the web service only (service token)."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from ..auth import ServicePrincipal
from ..deps import LLM
from ..llm import LLMError, LLMRateLimited
from ..profile.extract import extract_profile, not_verbatim
from ..profile.schema import ProfileExtraction

router = APIRouter()


class ExtractRequest(BaseModel):
    # Masked resume text: the web service removes contact details before calling.
    text: str = Field(min_length=1, max_length=40_000)


class ExtractResponse(BaseModel):
    profile: ProfileExtraction
    not_verbatim: list[str]
    model: str


@router.post("/v1/profile/extract")
async def extract(body: ExtractRequest, _: ServicePrincipal, llm: LLM) -> ExtractResponse:
    try:
        result = await extract_profile(llm, body.text)
    except LLMRateLimited as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, exc.message) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message) from exc
    return ExtractResponse(
        profile=result.value,
        not_verbatim=not_verbatim(result.value, body.text),
        model=result.model,
    )
