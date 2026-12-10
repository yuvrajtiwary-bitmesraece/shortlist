# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The messages for one approved resume (spec 3.6 nodes 12 and 13, 3.8).

`compose()` fills the user's templates (no model); the only model-written piece is the
cold email's "why me" line, passed in already checked. `replace()` stores a run's
drafts, replacing any it had (a retried finalize writes them once).
"""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from uuid_utils.compat import uuid7

from .. import sql
from ..db import Database
from . import templates
from .why_me import Line


@dataclass(frozen=True)
class Sender:
    name: str = ""
    links: dict[str, str] = field(default_factory=dict)
    brief: str = ""
    premium: bool = False
    templates: dict[str, Any] = field(default_factory=dict)
    job_url: str = ""


async def sender(db: Database, user_id: UUID, job_id: UUID) -> Sender:
    async with db.connection() as conn:
        row = await (
            await conn.execute(sql.OUTREACH_SENDER, {"user_id": user_id, "job_id": job_id})
        ).fetchone()
    if row is None:
        return Sender()
    return Sender(
        name=row["full_name"] or "",
        links={k: str(v) for k, v in (row["links"] or {}).items() if v},
        brief=row["brief_line"] or "",
        premium=bool(row["linkedin_premium"]),
        templates=row["templates"] if isinstance(row["templates"], dict) else {},
        job_url=row["job_url"] or "",
    )


def resume_link(web_origin: str, share_token: str) -> str:
    return f"{web_origin.rstrip('/')}/r/{share_token}" if share_token else ""


def given(
    who: Sender,
    job: dict[str, Any],
    parsed: dict[str, Any],
    link: str,
    *,
    why_me_line: str = "",
    first_name: str = templates.GREETING_NAME,
) -> dict[str, str]:
    """The placeholder values for one job (and one person, if `first_name` is given)."""
    return templates.values(
        my_name=who.name,
        company=job.get("company") or parsed.get("company") or "",
        role=job.get("title") or parsed.get("title") or "",
        location=job.get("location") or parsed.get("location") or "",
        job_id=str(parsed.get("job_id") or ""),
        job_link=who.job_url,
        resume_link=link,
        brief=who.brief,
        linkedin=who.links.get("linkedin", ""),
        github=who.links.get("github", ""),
        why_me_line=why_me_line,
        first_name=first_name,
    )


def compose(
    who: Sender,
    job: dict[str, Any],
    parsed: dict[str, Any],
    link: str,
    why_me: Line,
) -> list[dict[str, Any]]:
    """Connection note, referral request and cold email, as outreach_drafts rows."""
    chosen = templates.effective(who.templates)
    filled = given(who, job, parsed, link, why_me_line=why_me.text)
    note = templates.connection_note(chosen["connection_note"], filled, premium=who.premium)
    referral = templates.referral_request(chosen["referral_request"], filled)
    email = templates.cold_email(chosen["cold_email_subject"], chosen["cold_email_body"], filled)
    return [
        {
            "kind": note.kind,
            "subject": "",
            "body": note.body,
            "char_count": note.char_count,
            "meta": {
                "char_limit": note.char_limit,
                "premium": who.premium,
                "shortened": list(note.shortened),
            },
        },
        {
            "kind": referral.kind,
            "subject": "",
            "body": referral.body,
            "char_count": referral.char_count,
            "meta": {},
        },
        {
            "kind": email.kind,
            "subject": email.subject,
            "body": email.body,
            "char_count": email.char_count,
            "meta": {
                "max_words": email.max_words,
                "word_count": email.word_count,
                "shortened": list(email.shortened),
                "why_me": bool(why_me.text),
                # Kept so emails to named people reuse it (people.py).
                "why_me_line": why_me.text,
                "why_me_evidence_ids": list(why_me.evidence_ids),
                "why_me_left_out": why_me.left_out,
            },
        },
    ]


async def replace(
    db: Database, *, run_id: UUID, user_id: UUID, job_id: UUID, drafts: list[dict[str, Any]]
) -> None:
    async with db.connection() as conn, conn.transaction():
        await conn.execute(sql.DELETE_RUN_DRAFTS, {"run_id": run_id})
        for draft in drafts:
            await conn.execute(
                sql.INSERT_OUTREACH_DRAFT,
                {
                    "id": uuid7(),
                    "user_id": user_id,
                    "job_id": job_id,
                    "run_id": run_id,
                    "kind": draft["kind"],
                    "subject": draft["subject"],
                    "body": draft["body"],
                    "char_count": draft["char_count"],
                    "meta": Jsonb(draft["meta"]),
                },
            )
