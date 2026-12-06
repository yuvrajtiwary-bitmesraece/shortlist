"""Connection notes and referral requests for named people (spec 3.8, 3.9).

The same templates and shortening rules as the job's own messages, with the person's
first name instead of "there". No model: templates are filled in code. Web sends only
an id and a first name per person; nothing else about them comes here.
"""

import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from .. import sql
from ..db import Database
from ..jobs.store import JobRow
from . import drafts, templates

MAX_PEOPLE = 10
MAX_FIRST_NAME = 40
_NAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|['\-])*$")


def safe_first_name(text: str) -> str:
    """A first name we're willing to put in a message, or "there"."""
    name = " ".join((text or "").split())
    if len(name) < 2 or len(name) > MAX_FIRST_NAME or not _NAME.match(name):
        return templates.GREETING_NAME
    return name


@dataclass(frozen=True)
class Person:
    id: UUID
    first_name: str


async def share_link(db: Database, user_id: UUID, job_id: UUID, web_origin: str) -> str:
    """The latest approved resume's share link, unless the user turned it off."""
    async with db.connection() as conn:
        row = await (
            await conn.execute(sql.LATEST_SHARE_LINK, {"user_id": user_id, "job_id": job_id})
        ).fetchone()
    if row is None or not row["share_enabled"]:
        return ""
    return drafts.resume_link(web_origin, row["share_token"] or "")


def write(who: drafts.Sender, job: JobRow, link: str, people: list[Person]) -> list[dict[str, Any]]:
    chosen = templates.effective(who.templates)
    details = {"company": job.company, "title": job.title, "location": job.location}
    out = []
    for person in people:
        filled = drafts.given(
            who, details, job.parsed or {}, link, first_name=safe_first_name(person.first_name)
        )
        note = templates.connection_note(chosen["connection_note"], filled, premium=who.premium)
        referral = templates.referral_request(chosen["referral_request"], filled)
        out.append(
            {
                "id": str(person.id),
                "connection_note": {
                    "body": note.body,
                    "char_count": note.char_count,
                    "char_limit": note.char_limit,
                    "premium": who.premium,
                    "shortened": list(note.shortened),
                },
                "referral_request": {"body": referral.body, "char_count": referral.char_count},
            }
        )
    return out


async def notes(
    db: Database, user_id: UUID, job: JobRow, people: list[Person], web_origin: str
) -> list[dict[str, Any]]:
    who = await drafts.sender(db, user_id, job.id)
    link = await share_link(db, user_id, job.id, web_origin)
    return write(who, job, link, people)
