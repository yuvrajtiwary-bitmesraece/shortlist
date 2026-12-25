# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Runs, run events and fit reports: reads and writes (statements in sql.py).

Trials (spec 3.12): a trial run reserves one when it starts (in the same transaction as
the insert, so a refused insert gives it back). The reservation is consumed when the
resume reaches the review screen (or the run completes) and refunded when the run fails
or is stopped. A used one marks the run, so retrying it after a later failure is free.
Every app-key start or restart takes one advisory lock and counts the
app-key runs going, so at most APP_MAX_CONCURRENT_RUNS run at once.
"""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from psycopg import errors
from psycopg.types.json import Jsonb

from .. import sql
from ..db import Database


class ActiveRunExists(Exception):
    """The database's one-active-run-per-user index refused a second run."""


# What a start or restart came to.
Outcome = Literal["ok", "busy", "no_trial", "moved"]
# What happens to a reserved trial when a segment ends.
Settle = Literal["keep", "consume", "refund"]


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


async def expire_stale(
    db: Database,
    user_id: UUID,
    stale_s: int,
    message: str,
    *,
    waiting_s: int,
    waited_message: str,
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            sql.EXPIRE_STALE_RUNS,
            {
                "user_id": user_id,
                "stale_s": stale_s,
                "message": message,
                "waiting_s": waiting_s,
                "waited_message": waited_message,
            },
        )


async def _room(conn: Any, cap: int, stale_s: int) -> bool:
    """Under the lock: is there room for one more app-key run?"""
    await conn.execute(sql.APP_RUN_LOCK)
    row = await (await conn.execute(sql.ACTIVE_APP_RUNS, {"stale_s": stale_s})).fetchone()
    return int(row["n"]) < cap


async def _reserve(conn: Any, user_id: UUID) -> bool:
    row = await (await conn.execute(sql.RESERVE_TRIAL, {"user_id": user_id})).fetchone()
    return row is not None


async def insert_run(
    db: Database,
    run_id: UUID,
    user_id: UUID,
    job_id: UUID,
    billing: str,
    *,
    cap: int,
    stale_s: int,
) -> Outcome:
    """One transaction: the cap (app-key runs), the trial (trial runs), the insert."""
    try:
        async with db.connection() as conn, conn.transaction():
            if billing != "own_key" and not await _room(conn, cap, stale_s):
                return "busy"
            reserved = billing == "trial"
            if reserved and not await _reserve(conn, user_id):
                return "no_trial"
            await conn.execute(
                sql.INSERT_RUN,
                {
                    "run_id": run_id,
                    "user_id": user_id,
                    "job_id": job_id,
                    "billing": billing,
                    "thread_id": str(run_id),
                    "trial_reserved": reserved,
                },
            )
    except errors.UniqueViolation as exc:
        raise ActiveRunExists() from exc
    return "ok"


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


@dataclass(frozen=True)
class Claimed:
    user_id: UUID
    job_id: UUID
    billing: str


async def claim_queued(db: Database, run_id: UUID) -> Claimed | None:
    """Queued → running, for a background run. None if it isn't queued (already
    started by an earlier delivery, finished, or gone)."""
    async with db.connection() as conn:
        cursor = await conn.execute(sql.CLAIM_QUEUED_RUN, {"run_id": run_id})
        row = await cursor.fetchone()
    if row is None:
        return None
    return Claimed(user_id=row["user_id"], job_id=row["job_id"], billing=row["billing"])


async def run_status(db: Database, run_id: UUID) -> str | None:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.RUN_STATUS, {"run_id": run_id})
        row = await cursor.fetchone()
    return str(row["status"]) if row else None


async def fit_reported(db: Database, run_id: UUID) -> bool:
    async with db.connection() as conn:
        cursor = await conn.execute(sql.FIT_REPORTED, {"run_id": run_id})
        row = await cursor.fetchone()
    return bool(row and row["reported"])


class _Moved(Exception):
    """The run left `from_status` first: roll the restart back."""


async def restart(
    db: Database,
    run_id: UUID,
    user_id: UUID,
    from_status: str,
    *,
    billing: str,
    cap: int,
    stale_s: int,
) -> Outcome:
    """Back to running if the run is still `from_status` ("moved" if it isn't). A
    retried trial run reserves a trial again, unless its own was used already (the fit
    report came out before it failed, say): one free run pays for one run, however
    many tries it takes. App-key runs wait for room."""
    try:
        async with db.connection() as conn, conn.transaction():
            if billing != "own_key" and not await _room(conn, cap, stale_s):
                return "busy"
            reserve = False
            if billing == "trial" and from_status == "failed":
                params = {"run_id": run_id, "user_id": user_id, "from_status": from_status}
                row = await (await conn.execute(sql.RETRY_TRIAL_USED, params)).fetchone()
                if row is None:
                    raise _Moved()
                reserve = not row["trial_used"]
            if reserve and not await _reserve(conn, user_id):
                return "no_trial"
            cursor = await conn.execute(
                sql.RESTART_RUN,
                {
                    "run_id": run_id,
                    "user_id": user_id,
                    "from_status": from_status,
                    "reserve": reserve,
                    "billing": billing,
                },
            )
            if await cursor.fetchone() is None:
                raise _Moved()
    except _Moved:
        return "moved"  # the transaction rolled back, with any trial it reserved
    except errors.UniqueViolation as exc:
        raise ActiveRunExists() from exc
    return "ok"


async def finish_segment(
    db: Database,
    run_id: UUID,
    status: str,
    usage: Usage,
    *,
    settle: Settle = "keep",
    error_code: str = "",
    error_message: str = "",
) -> None:
    final = status in ("completed", "failed", "cancelled")
    async with db.connection() as conn, conn.transaction():
        if settle != "keep":
            cursor = await conn.execute(
                sql.SETTLE_TRIAL, {"run_id": run_id, "used": settle == "consume"}
            )
            row = await cursor.fetchone()
            if row is not None and settle == "refund":
                await conn.execute(sql.REFUND_TRIAL, {"user_id": row["user_id"]})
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
