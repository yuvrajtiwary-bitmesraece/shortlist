"""Profile extraction (spec 3.4). Called by the web service only (service token).

It runs on Shortlist's key and is counted in today's usage, but it isn't blocked by the
budget: a new user can't add a key before they have a profile.
"""

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from .. import quota
from ..auth import ServicePrincipal
from ..deps import LLM
from ..llm import LLMError, LLMOverloaded, LLMRateLimited
from ..profile.extract import extract_profile, not_verbatim
from ..profile.schema import ProfileExtraction
from .errors import overloaded

router = APIRouter()


class ExtractRequest(BaseModel):
    # Masked resume text: the web service removes contact details before calling.
    text: str = Field(min_length=1, max_length=40_000)


class ExtractResponse(BaseModel):
    profile: ProfileExtraction
    not_verbatim: list[str]
    model: str


@router.post("/v1/profile/extract")
async def extract(
    body: ExtractRequest, _: ServicePrincipal, llm: LLM, request: Request
) -> ExtractResponse:
    metered = quota.MeteredLLM(llm, request.app.state.db, quota.APP)
    try:
        result = await extract_profile(metered, body.text)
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
