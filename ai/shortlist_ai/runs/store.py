"""Runs, run events and fit reports: reads and writes (statements in sql.py)."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import errors
from psycopg.types.json import Jsonb

from .. import sql
from ..db import Database


class ActiveRunExists(Exception):
    """The database's one-active-run-per-user index refused a second run."""


@dataclass(frozen=True)
class RunRow:
    id: UUID
    job_id: UUID
    status: str
    billing: str


@dataclass
class Usage:
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


async def start_check(db: Database, user_id: UUID, job_id: UUID) -> bool | None:
    """None if the job isn't in the user's inbox; otherwise whether they're staff."""
    async with db.connection() as conn:
        cursor = await conn.execute(sql.RUN_START_CHECK, {"user_id": user_id, "job_id": job_id})
        row = await cursor.fetchone()
    return None if row is None else bool(row["is_staff"])


async def expire_stale(db: Database, user_id: UUID, stale_s: int, message: str) -> None:
    async with db.connection() as conn:
        await conn.execute(
            sql.EXPIRE_STALE_RUNS, {"user_id": user_id, "stale_s": stale_s, "message": message}
        )


async def insert_run(db: Database, run_id: UUID, user_id: UUID, job_id: UUID, billing: str) -> None:
    try:
        async with db.connection() as conn:
            await conn.execute(
                sql.INSERT_RUN,
                {
                    "run_id": run_id,
                    "user_id": user_id,
                    "job_id": job_id,
                    "billing": billing,
                    "thread_id": str(run_id),
                },
            )
    except errors.UniqueViolation as exc:
        raise ActiveRunExists() from exc


async def pending_interrupt(db: Database, run_id: UUID) -> str | None:
    """The kind of question a paused run waits on ("knockout_confirm" or "review")."""
    async with db.connection() as conn:
        row = await (await conn.execute(sql.PENDING_INTERRUPT, {"run_id": run_id})).fetchone()
    return row["kind"] if row else None


async def run_for_user(db: Database, run_id: UUID, user_id: UUID) -> RunRow | None:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.RUN_FOR_USER, {"run_id": run_id, "user_id": user_id})
        row = await cursor.fetchone()
    if row is None:
        return None
    return RunRow(id=row["id"], job_id=row["job_id"], status=row["status"], billing=row["billing"])


async def restart(db: Database, run_id: UUID, user_id: UUID, from_status: str) -> bool:
    """Back to running if the run is still `from_status`. False if it moved on."""
    try:
        async with db.connection() as conn:
            cursor = await conn.execute(
                sql.RESTART_RUN,
                {"run_id": run_id, "user_id": user_id, "from_status": from_status},
            )
            row = await cursor.fetchone()
    except errors.UniqueViolation as exc:
        raise ActiveRunExists() from exc
    return row is not None


async def finish_segment(
    db: Database,
    run_id: UUID,
    status: str,
    usage: Usage,
    *,
    error_code: str = "",
    error_message: str = "",
) -> None:
    final = status in ("completed", "failed", "cancelled")
    async with db.connection() as conn:
        await conn.execute(
            sql.FINISH_SEGMENT,
            {
                "run_id": run_id,
                "status": status,
                "error_code": error_code[:40],
                "error_message": error_message[:300],
                "final": final,
                "llm_calls": usage.llm_calls,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
            },
        )


async def last_event_seq(db: Database, run_id: UUID) -> int:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.LAST_EVENT_SEQ, {"run_id": run_id})
        row = await cursor.fetchone()
    return int(row["seq"]) if row else 0


async def insert_event(
    db: Database,
    run_id: UUID,
    seq: int,
    type_: str,
    step: str,
    message: str,
    data: dict[str, Any],
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            sql.INSERT_RUN_EVENT,
            {
                "run_id": run_id,
                "seq": seq,
                "type": type_,
                "step": step[:40],
                "message": message[:300],
                "data": Jsonb(data),
            },
        )


async def save_fit_report(
    db: Database,
    run_id: UUID,
    *,
    score: int,
    requirements: list[dict[str, Any]],
    knockouts: list[dict[str, Any]],
    recommendation: str,
    summary: str,
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            sql.UPSERT_FIT_REPORT,
            {
                "run_id": run_id,
                "score": score,
                "requirements": Jsonb(requirements),
                "knockouts": Jsonb(knockouts),
                "recommendation": recommendation,
                "summary": summary,
            },
        )
