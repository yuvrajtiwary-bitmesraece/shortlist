"""Running the agent and streaming its progress (spec 3.6 Runtime, 8).

A run goes in segments: start → (interrupt) → resume → … Each segment:
- runs the graph with the Postgres checkpointer (thread id = run id), so a resume or a
  retry in another process picks up exactly where the last one stopped;
- writes every progress event to run_events (a reload, or the polling fallback, shows
  the same timeline) and sends it to the browser as Server-Sent Events;
- stops after `run_segment_timeout_s`, marking the run failed with "Try again";
- runs in its own task, so a browser that disconnects doesn't stop the segment.

Every error ends as a plain message on the run; details only go to the log.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel
from uuid_utils.compat import uuid7

from ..db import Database
from ..graphs.application.deps import Deps, RunFailure
from ..llm import Generation, LLMClient, LLMError, Task
from ..settings import Settings
from . import store

logger = logging.getLogger(__name__)

HEARTBEAT_S = 10.0  # Vercel: keep idle streams alive with periodic data
STALE_RUN_S = 600  # longer than any function may run (300 s on Vercel Hobby)

DONE = "Fit check done."
STOPPED = "Stopped here, as you chose. Your fit report stays on this page."
STALE = "This run stopped unexpectedly. Please start it again."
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


async def create_run(db: Database, user_id: UUID, job_id: UUID) -> tuple[UUID, str]:
    is_staff = await store.start_check(db, user_id, job_id)
    if is_staff is None:
        raise RunRejected(404, "We couldn't find that job.")
    await store.expire_stale(db, user_id, STALE_RUN_S, STALE)
    run_id: UUID = uuid7()
    # Trials (reserve, consume, refund) arrive in Block 9; owners never use one.
    billing = "owner" if is_staff else "trial"
    try:
        await store.insert_run(db, run_id, user_id, job_id, billing)
    except store.ActiveRunExists as exc:
        raise RunRejected(
            409, "You already have a run going. Wait for it to finish, then try again."
        ) from exc
    return run_id, billing


async def prepare_resume(
    db: Database,
    run_id: UUID,
    user_id: UUID,
    decision: str | None,
    review: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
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
    try:
        moved = await store.restart(db, run_id, user_id, run.status)
    except store.ActiveRunExists as exc:
        raise RunRejected(
            409, "You already have a run going. Wait for it to finish, then try again."
        ) from exc
    if not moved:
        raise RunRejected(409, "This run has moved on. Reload the page.")
    return graph_input, initial_state(run_id, user_id, run.job_id, run.billing)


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
    seq = 0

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
        async with asyncio.timeout(settings.run_segment_timeout_s):
            if graph_input is None and not (await graph.aget_state(config)).next:
                graph_input = initial  # a retry with nothing checkpointed: start over
            async for mode, payload in graph.astream(
                graph_input, config, stream_mode=["updates", "custom"], durability="sync"
            ):
                event = cast("dict[str, Any]", payload)
                if mode == "custom":
                    await record(event["type"], event["step"], event["message"], event["data"])
                elif "__interrupt__" in event:
                    value = event["__interrupt__"][0].value
                    await record("awaiting_input", value["step"], value["question"], value)
            snapshot = await graph.aget_state(config)
        if snapshot.interrupts:
            status = "awaiting_input"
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
        status, error_code, error_message = "failed", type(exc).__name__, exc.message
    except Exception:
        logger.exception("run segment failed run_id=%s", run_id)
        status, error_code, error_message = "failed", "error", GENERIC
    finally:
        usage = getattr(llm, "usage", store.Usage())
        try:
            if status == "failed":
                await record("error", "", error_message, {"code": error_code})
            await store.finish_segment(
                db, run_id, status, usage, error_code=error_code, error_message=error_message
            )
        except Exception:
            logger.exception("couldn't record the end of run_id=%s", run_id)
        await queue.put(sse("end", {"status": status, "message": error_message}))
        await queue.put(None)


async def stream_segment(
    deps: Deps,
    settings: Settings,
    run_id: UUID,
    graph_input: Any,
    initial: dict[str, Any],
) -> AsyncIterator[str]:
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    task = asyncio.create_task(_execute(deps, settings, run_id, graph_input, initial, queue))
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
