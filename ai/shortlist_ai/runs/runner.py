# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Running the agent and streaming its progress (spec 3.6 Runtime, 8).

A run goes in segments: start → (interrupt) → resume → … Each segment:
- runs the graph with the Postgres checkpointer (thread id = run id), so a resume or a
  retry in another process picks up exactly where the last one stopped;
- writes every progress event to run_events (a reload, or the polling fallback, shows
  the same timeline) and sends it to the browser as Server-Sent Events;
- stops after `run_segment_timeout_s`, marking the run failed with "Try again";
- runs in its own task, so a browser that disconnects doesn't stop the segment.

Who pays is decided when the run starts (quota.py, spec 3.12) and stored on the run:
`own_key` runs use the user's Gemini key; `trial` and `owner` runs use Shortlist's key
inside the daily budget and the concurrency cap. A trial is reserved at the start,
consumed at the review screen and refunded if the run fails or is stopped.

Every error ends as a plain message on the run; details only go to the log.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import structlog
from pydantic import BaseModel
from uuid_utils.compat import uuid7

from .. import quota, tracing
from ..db import Database
from ..embed.embedder import Embedder
from ..graphs.application.deps import Deps, RunFailure
from ..llm import Generation, LLMClient, LLMError, Task
from ..resumes.store import header as resume_header
from ..settings import Settings
from . import store

logger = logging.getLogger(__name__)

HEARTBEAT_S = 10.0  # Vercel: keep idle streams alive with periodic data
STALE_RUN_S = 360  # longer than any function may run (300 s on Vercel Hobby)
END_PAUSES_S = (0.5, 2.0)  # between tries at writing how a run ended
UNANSWERED_S = 86_400  # a deal-breaker question left a day closes the run (its trial is used)

DONE = "Fit check done."
STOPPED = "Stopped here, as you chose. Your fit report stays on this page."
STALE = "This run stopped unexpectedly. Please start it again."
UNANSWERED = "This run waited a day for your answer, so it stopped. Its fit report stays."
ACTIVE = "You already have a run going. Wait for it to finish, then try again."
TIMED_OUT = "This took too long and stopped. Try again: it picks up where it left off."
GENERIC = "Something went wrong on our side. Please try again."

# Strong references: asyncio only keeps weak ones to running tasks.
_SEGMENTS: set[asyncio.Task[None]] = set()


class RunRejected(Exception):
    """The request can't start or resume a run. `message` is shown to the user."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class CountingLLM:
    """Counts one run's LLM calls and tokens (stored on the run)."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.usage = store.Usage()

    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        generation = await self._inner.structured(
            task, schema, system, user, max_output_tokens=max_output_tokens
        )
        self.usage.llm_calls += 1
        self.usage.input_tokens += generation.input_tokens
        self.usage.output_tokens += generation.output_tokens
        return generation


def sse(event: str, data: dict[str, Any], event_id: int | None = None) -> str:
    """One Server-Sent Event. json.dumps escapes newlines, so data is a single line."""
    head = f"id: {event_id}\n" if event_id is not None else ""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"{head}event: {event}\ndata: {payload}\n\n"


def initial_state(run_id: UUID, user_id: UUID, job_id: UUID, billing: str) -> dict[str, Any]:
    return {
        "run_id": str(run_id),
        "user_id": str(user_id),
        "job_id": str(job_id),
        "billing": billing,
    }


@dataclass(frozen=True)
class AppClients:
    """Shortlist's own clients (app.state); a user's key builds its own."""

    llm: LLMClient
    embedder: Embedder


@dataclass(frozen=True)
class Started:
    run_id: UUID
    payer: quota.Payer


def _refused(exc: quota.Refused) -> RunRejected:
    return RunRejected(exc.status_code, exc.message)


def _outcome(outcome: store.Outcome, settings: Settings) -> None:
    if outcome == "busy":
        raise RunRejected(429, quota.BUSY)
    if outcome == "no_trial":
        raise RunRejected(403, quota.no_trials(settings.trial_runs_per_user))
    if outcome == "moved":
        raise RunRejected(409, "This run has moved on. Reload the page.")


async def create_run(
    db: Database,
    settings: Settings,
    user_id: UUID,
    job_id: UUID,
    app: AppClients,
    now: datetime | None = None,
) -> Started:
    found = await quota.account(db, user_id, job_id)
    if found is None:
        raise RunRejected(404, "We couldn't find that job.")
    await store.expire_stale(
        db, user_id, STALE_RUN_S, STALE, waiting_s=UNANSWERED_S, waited_message=UNANSWERED
    )
    if not found.has_key and not found.is_staff and found.trials_left == 0:
        raise RunRejected(403, quota.no_trials(settings.trial_runs_per_user))
    try:
        payer = await quota.choose(
            db,
            settings,
            user_id,
            found,
            app.llm,
            app.embedder,
            calls=quota.RUN_CALLS,
            now=now,
        )
    except quota.Refused as exc:
        raise _refused(exc) from exc
    run_id: UUID = uuid7()
    try:
        outcome = await store.insert_run(
            db,
            run_id,
            user_id,
            job_id,
            payer.billing,
            cap=settings.app_max_concurrent_runs,
            stale_s=STALE_RUN_S,
        )
    except store.ActiveRunExists as exc:
        raise RunRejected(409, ACTIVE) from exc
    _outcome(outcome, settings)
    return Started(run_id, payer)


async def _payer_for_run(
    db: Database,
    settings: Settings,
    user_id: UUID,
    job_id: UUID,
    billing: str,
    app: AppClients,
    *,
    retry: bool = False,
) -> quota.Payer:
    """A resumed run keeps its billing. An own-key run needs the key to still work. A
    failed run tried again moves to the user's own key if they saved one since: the
    message that stopped it may have asked for exactly that."""
    if billing != quota.OWN_KEY and not retry:
        return quota.app_payer(db, billing, app.llm, app.embedder)
    found = await quota.account(db, user_id, job_id)
    key = quota.own_key(settings, found) if found is not None else None
    if key is None:
        if billing != quota.OWN_KEY:
            return quota.app_payer(db, billing, app.llm, app.embedder)
        raise RunRejected(403, quota.KEY_INVALID)
    return quota.own_payer(db, settings, user_id, key, app.llm, app.embedder)


async def prepare_resume(
    db: Database,
    settings: Settings,
    run_id: UUID,
    user_id: UUID,
    decision: str | None,
    app: AppClients,
    review: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any], quota.Payer]:
    """What to feed the graph next: the user's answer to the pending question (a yes/no
    for a deal-breaker, review decisions for the resume), or None to retry a failed
    segment from its last checkpoint. Marks the run running again."""
    from langgraph.types import Command

    run = await store.run_for_user(db, run_id, user_id)
    if run is None:
        raise RunRejected(404, "We couldn't find that run.")
    graph_input: Any
    if run.status == "awaiting_input":
        if await store.pending_interrupt(db, run_id) == "review":
            if review is None:
                raise RunRejected(400, "Send your review: keep, edit or remove each line.")
            graph_input = Command(resume=review)
        else:
            if decision is None:
                raise RunRejected(400, "Choose yes or no.")
            graph_input = Command(resume=decision)
    elif run.status == "failed":
        graph_input = None
    elif run.status in ("queued", "running"):
        raise RunRejected(409, "This run is still going.")
    else:
        raise RunRejected(409, "This run has finished. Start a new check instead.")
    payer = await _payer_for_run(
        db, settings, user_id, run.job_id, run.billing, app, retry=run.status == "failed"
    )
    try:
        outcome = await store.restart(
            db,
            run_id,
            user_id,
            run.status,
            billing=payer.billing,
            cap=settings.app_max_concurrent_runs,
            stale_s=STALE_RUN_S,
        )
    except store.ActiveRunExists as exc:
        raise RunRejected(409, ACTIVE) from exc
    _outcome(outcome, settings)
    return graph_input, initial_state(run_id, user_id, run.job_id, payer.billing), payer


BACKGROUND_NEEDS_KEY = (
    "Shortlist prepares jobs in the background only with your own Gemini key. Open the "
    "job and start the check yourself."
)


async def run_in_background(
    db: Database, settings: Settings, run_id: UUID, app: AppClients, storage: Any
) -> str:
    """A background run (EarlyBird auto-prepare, spec 3.6, 3.14): QStash delivers it, it
    runs to its first stop (the review screen, or a deal-breaker question) and the run
    row says how it went. Only own-key runs go in the background, so no trial is ever
    spent without a click. Returns the run's status afterwards; a second delivery of
    the same message changes nothing."""
    claimed = await store.claim_queued(db, run_id)
    if claimed is None:
        return await store.run_status(db, run_id) or "missing"
    try:
        if claimed.billing != quota.OWN_KEY:
            raise RunRejected(403, BACKGROUND_NEEDS_KEY)
        payer = await _payer_for_run(
            db, settings, claimed.user_id, claimed.job_id, claimed.billing, app
        )
    except RunRejected as exc:
        seq = await store.last_event_seq(db, run_id) + 1
        await store.insert_event(db, run_id, seq, "error", "", exc.message, {"code": "key"})
        await store.finish_segment(
            db, run_id, "failed", store.Usage(), error_code="key", error_message=exc.message
        )
        return "failed"
    deps = Deps(db, CountingLLM(payer.llm), payer.embedder, storage, settings)
    initial = initial_state(run_id, claimed.user_id, claimed.job_id, claimed.billing)
    queue: asyncio.Queue[str | None] = asyncio.Queue()  # nobody listens; events are saved
    with structlog.contextvars.bound_contextvars(run_id=str(run_id)):
        await _execute(deps, settings, run_id, initial, initial, queue)
    return await store.run_status(db, run_id) or "missing"


def settle_for(
    status: str, interrupt_kind: str | None, *, fit_reported: bool = False, error_code: str = ""
) -> store.Settle:
    """Spec 3.12: consume at the review screen (the expensive work is done) or when the
    run completes; refund when it fails or the user stops; keep it while it waits at
    the deal-breaker question.

    Except: once the fit report is out, stopping at the deal-breaker, or a failure
    from the user's own data (error "run": no resume lines, say), uses the trial. The
    report took the model calls a trial pays for, and refunding it let one account
    get fit checks on Shortlist's key without end (security audit, 2026-12-09).
    Google failing, or ours, still gives it back."""
    if status == "completed" or (status == "awaiting_input" and interrupt_kind == "review"):
        return "consume"
    if fit_reported and (status == "cancelled" or error_code == "run"):
        return "consume"
    if status in ("failed", "cancelled"):
        return "refund"
    return "keep"


def _all_done(values: dict[str, Any]) -> bool:
    """The graph reached its end: its last step says so, or the user chose to stop."""
    return bool(values.get("done_message")) or values.get("decision") == "no"


async def _execute(
    deps: Deps,
    settings: Settings,
    run_id: UUID,
    graph_input: Any,
    initial: dict[str, Any],
    queue: asyncio.Queue[str | None],
) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from ..graphs.application.graph import build

    db = deps.db
    llm = deps.llm
    billing = str(initial.get("billing") or "")
    seq = 0
    interrupt_kind: str | None = None

    async def record(type_: str, step: str, message: str, data: dict[str, Any]) -> None:
        nonlocal seq
        seq += 1
        await store.insert_event(db, run_id, seq, type_, step, message, data)
        body = {"type": type_, "step": step, "message": message, "data": data}
        await queue.put(sse(type_, body, seq))

    status, error_code, error_message = "failed", "error", GENERIC
    try:
        seq = await store.last_event_seq(db, run_id)
        saver = AsyncPostgresSaver(await db.pool())
        graph = build(deps).compile(checkpointer=saver)
        config: Any = {"configurable": {"thread_id": str(run_id)}}
        user_id = UUID(initial["user_id"])
        name = await _name_to_mask(db, user_id) if settings.tracing_enabled else ""
        kind = "start" if graph_input is initial else "resume"
        with tracing.segment(
            settings, run_id=run_id, user_id=user_id, kind=kind, billing=billing, user_name=name
        ) as traced:
            async with asyncio.timeout(settings.run_segment_timeout_s):
                snapshot = await graph.aget_state(config) if graph_input is None else None
                if snapshot is not None and not snapshot.next and not _all_done(snapshot.values):
                    graph_input = initial  # a retry with nothing checkpointed: start over
                    snapshot = None
                # A retry where every step had run, and only the run's last write failed,
                # has nothing left to do but write it.
                if snapshot is None or snapshot.next:
                    async for mode, payload in graph.astream(
                        graph_input,
                        traced.config(config),
                        stream_mode=["updates", "custom"],
                        durability="sync",
                    ):
                        event = cast("dict[str, Any]", payload)
                        if mode == "custom":
                            await record(
                                event["type"], event["step"], event["message"], event["data"]
                            )
                        elif "__interrupt__" in event:
                            value = event["__interrupt__"][0].value
                            await record("awaiting_input", value["step"], value["question"], value)
                    snapshot = await graph.aget_state(config)
        if snapshot.interrupts:
            status = "awaiting_input"
            value = snapshot.interrupts[0].value
            interrupt_kind = value.get("kind") if isinstance(value, dict) else None
        elif snapshot.values.get("decision") == "no":
            status = "cancelled"
            await record("completed", "", STOPPED, {"status": status})
        else:
            status = "completed"
            done = str(snapshot.values.get("done_message") or DONE)
            await record("completed", "", done, {"status": status})
        error_code = error_message = ""
    except TimeoutError:
        status, error_code, error_message = "failed", "timeout", TIMED_OUT
    except RunFailure as exc:
        status, error_code, error_message = "failed", "run", exc.message
    except LLMError as exc:
        own = await quota.on_failure(db, UUID(initial["user_id"]), billing, exc)
        status, error_code, error_message = "failed", type(exc).__name__, own or exc.message
    except Exception:
        logger.exception("run segment failed")
        status, error_code, error_message = "failed", "error", GENERIC
    finally:
        usage = getattr(llm, "usage", store.Usage())
        if status == "failed":
            try:
                if not seq:  # reading it is what failed: a resumed run has events already
                    seq = await store.last_event_seq(db, run_id)
                await record("error", "", error_message, {"code": error_code})
            except Exception:  # the run's row, below, says the same
                logger.exception("couldn't record the run's error")

        async def finish() -> None:
            reported = status in ("failed", "cancelled") and await store.fit_reported(db, run_id)
            settle = settle_for(
                status, interrupt_kind, fit_reported=reported, error_code=error_code
            )
            await store.finish_segment(
                db,
                run_id,
                status,
                usage,
                settle=settle,
                error_code=error_code,
                error_message=error_message,
            )

        await _keep_trying(finish)
        await queue.put(sse("end", {"status": status, "message": error_message}))
        if settings.tracing_enabled:
            # Before the response ends: a serverless function may freeze right after.
            await asyncio.to_thread(tracing.flush, settings)
        await queue.put(None)


async def _keep_trying(finish: Callable[[], Awaitable[None]]) -> None:
    """Write how a run ended, again if the database just dropped the connection. A run
    whose end isn't written stays "running": its owner can't start or retry anything
    until it counts as stale."""
    for pause in (*END_PAUSES_S, None):
        try:
            await finish()
            return
        except Exception:
            logger.exception("couldn't record the end of the run")
        if pause is not None:
            await asyncio.sleep(pause)


async def _name_to_mask(db: Database, user_id: UUID) -> str:
    """The user's name, for the trace mask only (tracing.py). Never fails a run."""
    try:
        return (await resume_header(db, user_id)).name
    except Exception:
        logger.warning("couldn't read the name to mask for user's trace", exc_info=True)
        return ""


async def segment_over(run_id: UUID) -> None:
    """Wait until this run's segment is done here. The request that started it isn't over
    before that, even if the browser left: a serverless function may freeze as soon as its
    request ends, and the run would stay "running" with its work half done."""
    mine = [task for task in _SEGMENTS if task.get_name() == str(run_id)]
    if mine:
        await asyncio.wait(mine)


async def stream_segment(
    deps: Deps,
    settings: Settings,
    run_id: UUID,
    graph_input: Any,
    initial: dict[str, Any],
) -> AsyncIterator[str]:
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    # Every log line of the run carries its id: the task copies the context as it's made.
    with structlog.contextvars.bound_contextvars(run_id=str(run_id)):
        task = asyncio.create_task(
            _execute(deps, settings, run_id, graph_input, initial, queue), name=str(run_id)
        )
    _SEGMENTS.add(task)
    task.add_done_callback(_SEGMENTS.discard)
    yield sse("run", {"run_id": str(run_id)})
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), HEARTBEAT_S)
        except TimeoutError:
            yield ": keep-alive\n\n"
            continue
        if item is None:
            return
        yield item
