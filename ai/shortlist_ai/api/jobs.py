"""Job parsing (spec 3.5). Called by the web service only (service token).

Returns the parsed job (parsed once, then cached on the job for everyone) and this
user's deal-breakers, computed fresh from their profile each time.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from ..auth import ServicePrincipal
from ..deps import DB, LLM
from ..jobs import store
from ..jobs.knockouts import knockouts
from ..llm import LLMError, LLMRateLimited

router = APIRouter()


class ParseRequest(BaseModel):
    job_id: UUID
    user_id: UUID


@router.post("/v1/jobs/parse")
async def parse(body: ParseRequest, _service: ServicePrincipal, db: DB, llm: LLM) -> dict[str, Any]:
    job = await store.job_for_user(db, body.job_id, body.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    try:
        parsed, cached, model = await store.ensure_parsed(db, llm, job)
    except LLMRateLimited as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, exc.message) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message) from exc
    facts, _ = await store.profile_facts(db, body.user_id)
    return {
        "parsed": parsed.model_dump(mode="json"),
        "parsed_model": model,
        "cached": cached,
        "knockouts": [k.to_dict() for k in knockouts(parsed, facts)],
    }
