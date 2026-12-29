# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""How a run ends when something around it fails (2026-12-29): the database drops a
connection, the browser leaves, or the function was frozen since the last request."""

import asyncio
import subprocess
import sys
import uuid
from typing import Any, cast

import pytest
from psycopg import OperationalError, errors

from shortlist_ai import db as db_module
from shortlist_ai.api.runs import _stream
from shortlist_ai.db import Database
from shortlist_ai.graphs.application.deps import Deps
from shortlist_ai.jobs import store as job_store
from shortlist_ai.jobs.schema import ParsedJob
from shortlist_ai.llm import Generation, LLMKeyInvalid
from shortlist_ai.runs import runner, store
from shortlist_ai.settings import Settings

RUN, USER, JOB = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


class Rows:
    """The run's row and its events, on a database that drops its first connections."""

    def __init__(self, failing: dict[str, int]) -> None:
        self.failing = failing
        self.status = "running"
        self.settled: list[str] = []
        self.seqs = set(range(1, 13))  # a resumed run has events already

    def answer(self, name: str) -> None:
        if self.failing.get(name, 0):
            self.failing[name] -= 1
            raise OperationalError("server closed the connection unexpectedly")

    async def pool(self) -> None:
        return None


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> None:
    async def last_event_seq(db: Rows, _run: uuid.UUID) -> int:
        db.answer("last_event_seq")
        return max(db.seqs)

    async def insert_event(db: Rows, _run: uuid.UUID, seq: int, *_: Any) -> None:
        db.answer("insert_event")
        if seq in db.seqs:
            raise errors.UniqueViolation("run_events_run_seq")
        db.seqs.add(seq)

    async def fit_reported(db: Rows, _run: uuid.UUID) -> bool:
        db.answer("fit_reported")
        return True

    async def finish_segment(
        db: Rows, _run: uuid.UUID, status: str, _usage: Any, *, settle: str, **_: Any
    ) -> None:
        db.answer("finish_segment")
        db.status = status
        db.settled.append(settle)

    for new in (last_event_seq, insert_event, fit_reported, finish_segment):
        monkeypatch.setattr(store, new.__name__, new)
    monkeypatch.setattr(runner, "END_PAUSES_S", (0, 0))


async def run(rows: Rows, settings: Settings) -> str:
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    initial = runner.initial_state(RUN, USER, JOB, "trial")
    deps = Deps(cast(Any, rows), cast(Any, None), cast(Any, None), cast(Any, None))
    await runner._execute(deps, settings, RUN, None, initial, queue)
    return "".join(iter(queue.get_nowait, None))


@pytest.mark.parametrize(
    "failing",
    [
        {"last_event_seq": 1},
        {"last_event_seq": 9},  # the event can't be written at all: the row still is
        {"last_event_seq": 1, "insert_event": 9},
        {"last_event_seq": 1, "fit_reported": 1},
        {"last_event_seq": 1, "finish_segment": 2},
    ],
)
async def test_a_dropped_connection_never_leaves_the_run_running(
    failing: dict[str, int], settings: Settings, stub: None
) -> None:
    """It said "try again", and then "you already have a run going" for ten minutes."""
    rows = Rows(dict(failing))
    said = await run(rows, settings)
    assert rows.status == "failed"
    assert rows.settled == ["refund"]
    assert '"status":"failed"' in said.replace(" ", "")


@pytest.mark.parametrize("spec", ["2.3", "2.4"])  # how a server says the browser left
async def test_the_request_lasts_as_long_as_the_run_even_if_the_browser_leaves(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, spec: str
) -> None:
    done = asyncio.Event()

    async def execute(*_: Any) -> None:
        await asyncio.sleep(0.05)
        done.set()

    monkeypatch.setattr(runner, "_execute", execute)
    first = asyncio.Event()

    async def receive() -> dict[str, Any]:
        await first.wait()
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.body":
            first.set()
            if spec == "2.4":
                raise OSError("the browser left")

    response = _stream(cast(Any, None), settings, RUN, None, {})
    await response({"type": "http", "asgi": {"spec_version": spec}}, receive, send)
    assert done.is_set()


async def test_another_runs_segment_isnt_waited_for() -> None:
    task = asyncio.create_task(asyncio.sleep(5), name=str(uuid.uuid4()))
    runner._SEGMENTS.add(task)
    try:
        await asyncio.wait_for(runner.segment_over(RUN), timeout=1)
    finally:
        runner._SEGMENTS.discard(task)
        task.cancel()


async def test_connections_left_idle_too_long_are_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(db_module.time, "time", lambda: now[0])
    database = Database("postgresql://nobody@127.0.0.1:1/none")
    drained: list[float] = []

    async def drain() -> None:
        drained.append(now[0])

    async def opened() -> None: ...

    monkeypatch.setattr(database._pool, "open", opened)
    monkeypatch.setattr(database._pool, "drain", drain)
    await database.pool()
    now[0] += db_module.IDLE_S
    await database.pool()  # used a minute ago: the pool still looks after them
    assert drained == []
    now[0] += db_module.IDLE_S + 1  # frozen since
    await database.pool()
    await database.pool()
    assert drained == [now[0]]


# --- One reading of a job post, however many ask ---


class Posts:
    """No parsed twin; saves what it's given."""

    def __init__(self) -> None:
        self.saved = 0

    def connection(self) -> "Posts":
        return self

    async def __aenter__(self) -> "Posts":
        return self

    async def __aexit__(self, *_: Any) -> None: ...

    async def execute(self, statement: str, _params: Any) -> "Posts":
        self.saved += "UPDATE" in statement
        return self

    async def fetchone(self) -> None:
        return None


def new_job() -> job_store.JobRow:
    return job_store.JobRow(uuid.uuid4(), "", "", "", "Backend Engineer", None, "")


async def test_a_post_being_read_isnt_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    async def parse_job(llm: Any, _text: str) -> Generation[ParsedJob]:
        asked.append(llm)
        await asyncio.sleep(0.02)
        if llm == "bad key":
            raise LLMKeyInvalid()
        return Generation(ParsedJob(title="Backend Engineer"), "m")

    monkeypatch.setattr(job_store, "parse_job", parse_job)
    posts, job = Posts(), new_job()

    def ask(llm: str, job: job_store.JobRow) -> "asyncio.Task[job_store.Parsed]":
        return asyncio.create_task(job_store.ensure_parsed(cast(Any, posts), cast(Any, llm), job))

    page = ask("page", job)
    await asyncio.sleep(0)
    check = ask("run", job)
    await asyncio.sleep(0)
    page.cancel()  # the page's request ends; the run still gets its answer
    parsed, cached, _ = await check
    assert (parsed.title, cached, asked, posts.saved) == ("Backend Engineer", True, ["page"], 1)

    # Someone else's key failing isn't this one's trouble.
    other = new_job()
    first = ask("bad key", other)
    await asyncio.sleep(0)
    assert (await ask("run", other))[0].title == "Backend Engineer"
    with pytest.raises(LLMKeyInvalid):
        await first
    assert job_store._PARSING == {}


def test_the_app_starts_without_what_few_requests_need() -> None:
    """Each adds to every cold start: qstash and httpx were a quarter of it."""
    heavy = ("qstash", "httpx", "langgraph", "google.genai", "typst")
    code = f"import shortlist_ai.app, sys; print([m for m in {heavy} if m in sys.modules])"
    out = subprocess.run(  # noqa: S603 (our own code)
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().splitlines()[-1] == "[]"
