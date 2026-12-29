# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Jobs and profile facts: reads and writes (statements in sql.py), and parse-once."""

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from .. import sql
from ..db import Database
from ..llm import LLMClient
from .knockouts import ProfileFacts
from .parse import parse_job
from .schema import ParsedJob


@dataclass(frozen=True)
class JobRow:
    id: UUID
    title: str
    company: str
    location: str
    description: str
    parsed: dict[str, Any] | None
    parsed_model: str


async def job_for_user(db: Database, job_id: UUID, user_id: UUID) -> JobRow | None:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.JOB_FOR_USER, {"job_id": job_id, "user_id": user_id})
        row = await cursor.fetchone()
    if row is None:
        return None
    return JobRow(
        id=row["id"],
        title=row["title"],
        company=row["company"],
        location=row["location_raw"],
        description=row["description"],
        parsed=row["parsed"],
        parsed_model=row["parsed_model"],
    )


async def profile_facts(db: Database, user_id: UUID) -> tuple[ProfileFacts, int]:
    """The facts the rules need, and how many active evidence items the user has."""
    async with db.connection() as conn:
        cursor = await conn.execute(sql.PROFILE_FACTS, {"user_id": user_id})
        row = await cursor.fetchone()
    if row is None:
        return ProfileFacts(), 0
    facts = ProfileFacts(
        years_experience=float(row["years_experience"] or 0),
        city=row["city"] or "",
        degree=row["degree"] or "",
    )
    return facts, int(row["evidence_count"])


type Parsed = tuple[ParsedJob, bool, str]
_PARSING: dict[UUID, asyncio.Task[Parsed]] = {}  # jobs being read right now


async def ensure_parsed(db: Database, llm: LLMClient, job: JobRow) -> Parsed:
    """The job's parsed fields: from the row if parsed before, or from another row
    with the same text, else one LLM call. The result is saved on the job for everyone.
    Returns (parsed, was_cached, model).

    A new job's page asks for this as it opens, and "Check my fit" pressed meanwhile asked
    the model for the same post again: the second one waits for the first."""
    if job.parsed is not None:
        return ParsedJob.model_validate(job.parsed), True, job.parsed_model
    going = _PARSING.get(job.id)
    if going is not None and going.get_loop() is asyncio.get_running_loop():
        await asyncio.wait({going})
        if not going.cancelled() and going.exception() is None:
            parsed, _, model = going.result()
            return parsed, True, model
        # Its own trouble (its payer's key, say): this one asks for itself.
    task = asyncio.create_task(_parse(db, llm, job))
    _PARSING[job.id] = task

    def done(finished: asyncio.Task[Parsed]) -> None:
        if _PARSING.get(job.id) is finished:
            del _PARSING[job.id]
        if not finished.cancelled():
            finished.exception()  # seen: whoever asked may have left

    task.add_done_callback(done)
    return await asyncio.shield(task)  # the page leaving doesn't stop it for the run


async def _parse(db: Database, llm: LLMClient, job: JobRow) -> Parsed:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.PARSED_TWIN, {"job_id": job.id})
        twin = await cursor.fetchone()
    if twin is not None:
        parsed, model, cached = ParsedJob.model_validate(twin["parsed"]), twin["parsed_model"], True
    else:
        generation = await parse_job(llm, job.description)
        parsed, model, cached = generation.value, generation.model, False
    async with db.connection() as conn:
        await conn.execute(
            sql.SAVE_PARSED_JOB,
            {
                "job_id": job.id,
                "parsed": Jsonb(parsed.model_dump(mode="json")),
                "model": model[:100],
                "title": (parsed.title or "")[:300],
                "company": (parsed.company or "")[:200],
                "location": (parsed.location or "")[:300],
            },
        )
    return parsed, cached, model
