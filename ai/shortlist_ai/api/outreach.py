"""Messages for named people (spec 3.9). Called by the web service only (service token).

Templates only, no model, so it isn't limited to test accounts the way tailoring is.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..auth import ServicePrincipal
from ..deps import DB
from ..jobs import store as job_store
from ..outreach import people
from ..settings import Settings, get_settings

router = APIRouter()


class PersonIn(BaseModel):
    id: UUID
    first_name: str = Field(default="", max_length=200)


class PeopleRequest(BaseModel):
    user_id: UUID
    job_id: UUID
    people: list[PersonIn] = Field(min_length=1, max_length=people.MAX_PEOPLE)


@router.post("/v1/outreach/people")
async def people_notes(
    body: PeopleRequest,
    _service: ServicePrincipal,
    db: DB,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    job = await job_store.job_for_user(db, body.job_id, body.user_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that job.")
    found = [people.Person(p.id, p.first_name) for p in body.people]
    return {"notes": await people.notes(db, body.user_id, job, found, settings.web_origin)}
