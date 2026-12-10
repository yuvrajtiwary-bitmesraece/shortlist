# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Messages for named people (spec 3.8, 3.9, 3.10): a connection note and referral
request for a referrer, and a cold email for someone whose work address was found.

The same templates and shortening rules as the job's own messages, with the person's
first name instead of "there". No model: templates are filled in code, and the cold
email reuses the "why me" line already written (and checked) for the job's own cold
email. Web sends only an id, a first name and which messages it wants per person;
nothing else about them comes here.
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
CONNECTION_NOTE = "connection_note"
REFERRAL_REQUEST = "referral_request"
COLD_EMAIL = "cold_email"
KINDS = (CONNECTION_NOTE, REFERRAL_REQUEST, COLD_EMAIL)
NOTE_KINDS = (CONNECTION_NOTE, REFERRAL_REQUEST)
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
    kinds: tuple[str, ...] = NOTE_KINDS


async def share_link(db: Database, user_id: UUID, job_id: UUID, web_origin: str) -> str:
    """The latest approved resume's share link, unless the user turned it off."""
    async with db.connection() as conn:
        row = await (
            await conn.execute(sql.LATEST_SHARE_LINK, {"user_id": user_id, "job_id": job_id})
        ).fetchone()
    if row is None or not row["share_enabled"]:
        return ""
    return drafts.resume_link(web_origin, row["share_token"] or "")


async def why_me(db: Database, user_id: UUID, job_id: UUID) -> str:
    """The job's own "why me" line, or "" (none written, or written before it was kept)."""
    async with db.connection() as conn:
        row = await (
            await conn.execute(sql.LATEST_WHY_ME, {"user_id": user_id, "job_id": job_id})
        ).fetchone()
    return str(row["why_me_line"] or "") if row is not None else ""


def write(
    who: drafts.Sender,
    job: JobRow,
    link: str,
    people: list[Person],
    *,
    why_me_line: str = "",
) -> list[dict[str, Any]]:
    chosen = templates.effective(who.templates)
    details = {"company": job.company, "title": job.title, "location": job.location}
    out = []
    for person in people:
        filled = drafts.given(
            who,
            details,
            job.parsed or {},
            link,
            why_me_line=why_me_line,
            first_name=safe_first_name(person.first_name),
        )
        item: dict[str, Any] = {"id": str(person.id)}
        if CONNECTION_NOTE in person.kinds:
            note = templates.connection_note(chosen["connection_note"], filled, premium=who.premium)
            item[CONNECTION_NOTE] = {
                "body": note.body,
                "char_count": note.char_count,
                "char_limit": note.char_limit,
                "premium": who.premium,
                "shortened": list(note.shortened),
            }
        if REFERRAL_REQUEST in person.kinds:
            referral = templates.referral_request(chosen["referral_request"], filled)
            item[REFERRAL_REQUEST] = {"body": referral.body, "char_count": referral.char_count}
        if COLD_EMAIL in person.kinds:
            email = templates.cold_email(
                chosen["cold_email_subject"], chosen["cold_email_body"], filled
            )
            item[COLD_EMAIL] = {
                "subject": email.subject,
                "body": email.body,
                "word_count": email.word_count,
                "max_words": email.max_words,
                "shortened": list(email.shortened),
                "why_me": bool(why_me_line),
            }
        out.append(item)
    return out


async def notes(
    db: Database, user_id: UUID, job: JobRow, people: list[Person], web_origin: str
) -> list[dict[str, Any]]:
    who = await drafts.sender(db, user_id, job.id)
    link = await share_link(db, user_id, job.id, web_origin)
    wants_email = any(COLD_EMAIL in p.kinds for p in people)
    line = await why_me(db, user_id, job.id) if wants_email else ""
    return write(who, job, link, people, why_me_line=line)
