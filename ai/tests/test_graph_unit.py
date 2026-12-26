# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The agent graph with an in-memory checkpointer and stubbed data access: the node
order, progress events, the knockout interrupt and both answers to it. The Postgres
version of the same flow is in test_runs_db.py (CI)."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from shortlist_ai.embed.search import Hit
from shortlist_ai.graphs.application import graph as graph_module
from shortlist_ai.graphs.application.deps import Deps, RunFailure
from shortlist_ai.jobs import store as job_store
from shortlist_ai.jobs.knockouts import ProfileFacts
from shortlist_ai.jobs.parse import parse_job
from shortlist_ai.jobs.schema import ParsedJob
from shortlist_ai.llm import FakeLLM, fake_defaults
from shortlist_ai.runs import store as run_store

PARSED = {
    "title": "Backend Engineer",
    "must_have": [
        {"text": "Python and Django", "skills": ["Python", "Django"]},
        {"text": "PostgreSQL", "skills": ["PostgreSQL"]},
    ],
    "nice_to_have": [{"text": "Docker", "skills": ["Docker"]}],
}
FIT = {
    "requirements": [
        {"id": "r1", "status": "proven", "evidence": ["e1"], "note": "Built it."},
        {"id": "r2", "status": "partial", "evidence": ["e2"]},
        {"id": "r3", "status": "missing", "evidence": []},
    ],
    "summary": "Good match on Django.",
    "recommendation": "apply",
}


@dataclass
class World:
    parsed: dict[str, Any] | None = None
    facts: ProfileFacts = field(default_factory=lambda: ProfileFacts(years_experience=1))
    evidence_count: int = 4
    reports: list[dict[str, Any]] = field(default_factory=list)
    searches: list[list[str]] = field(default_factory=list)
    caught_up: int = 0
    by_words: bool = False


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    state = World()

    async def job_for_user(_db: Any, job_id: uuid.UUID, _user: uuid.UUID) -> job_store.JobRow:
        return job_store.JobRow(job_id, "", "", "", "A job post.", state.parsed, "")

    async def profile_facts(_db: Any, _user: uuid.UUID) -> tuple[ProfileFacts, int]:
        return state.facts, state.evidence_count

    async def ensure_parsed(
        _db: Any, llm: Any, job: job_store.JobRow
    ) -> tuple[ParsedJob, bool, str]:
        generation = await parse_job(llm, job.description)
        return generation.value, False, generation.model

    async def catch_up(_db: Any, _emb: Any, _user: uuid.UUID) -> None:
        assert not state.searches  # before the search, or it couldn't find those lines
        state.caught_up += 1

    async def search(
        _db: Any,
        _emb: Any,
        _user: uuid.UUID,
        queries: list[str],
        top: int,
        by_words: Callable[[], None],
    ) -> Any:
        state.searches.append(queries)
        if state.by_words:
            by_words()
        return [
            [
                Hit(
                    uuid.uuid4(),
                    f"Evidence for {q}",
                    "resume_bullet",
                    "Experience › X",
                    "",
                    0.03,
                    1,
                    1,
                )
            ]
            for q in queries
        ]

    async def save_fit_report(_db: Any, run_id: uuid.UUID, **report: Any) -> None:
        state.reports.append({"run_id": run_id, **report})

    monkeypatch.setattr(job_store, "job_for_user", job_for_user)
    monkeypatch.setattr(job_store, "profile_facts", profile_facts)
    monkeypatch.setattr(job_store, "ensure_parsed", ensure_parsed)
    monkeypatch.setattr(graph_module, "catch_up", catch_up)
    monkeypatch.setattr(graph_module, "search", search)
    monkeypatch.setattr(run_store, "save_fit_report", save_fit_report)
    return state


def compile_graph(llm: FakeLLM) -> Any:
    """The fit-check half: it stops before the draft (test_resume_graph_unit covers the
    resume half)."""
    deps = Deps(db=None, llm=llm, embedder=None)  # type: ignore[arg-type]
    return graph_module.build(deps).compile(
        checkpointer=InMemorySaver(), interrupt_before=["draft_resume"]
    )


async def drive(
    graph: Any, graph_input: Any, config: Any
) -> tuple[list[dict[str, Any]], list[Any]]:
    events, interrupts = [], []
    async for mode, payload in graph.astream(
        graph_input, config, stream_mode=["updates", "custom"]
    ):
        if mode == "custom":
            events.append(payload)
        elif "__interrupt__" in payload:  # empty for a static interrupt_before stop
            interrupts += [item.value for item in payload["__interrupt__"]]
    return events, interrupts


def start(run_id: uuid.UUID) -> tuple[dict[str, str], Any]:
    state = {"run_id": str(run_id), "user_id": str(uuid.uuid4()), "job_id": str(uuid.uuid4())}
    return state, {"configurable": {"thread_id": str(run_id)}}


async def test_a_search_by_words_only_says_so(world: World) -> None:
    world.by_words = True  # Google wouldn't embed the requirements
    graph = compile_graph(FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}))
    state, config = start(uuid.uuid4())
    events, _ = await drive(graph, state, config)
    warned = [e for e in events if e["type"] == "warning"]
    assert [(e["step"], e["message"]) for e in warned] == [
        ("retrieve_evidence", graph_module.BY_WORDS)
    ]
    assert world.caught_up == 1 and world.reports  # the run went on to its fit report


async def test_a_job_without_deal_breakers_runs_straight_through(world: World) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    graph = compile_graph(llm)
    run_id = uuid.uuid4()
    state, config = start(run_id)
    events, interrupts = await drive(graph, state, config)
    assert interrupts == []
    steps = [(e["type"], e["step"]) for e in events]
    assert steps == [
        ("step_started", "load_context"),
        ("step_finished", "load_context"),
        ("step_started", "parse_job"),
        ("step_finished", "parse_job"),
        ("step_started", "retrieve_evidence"),
        ("step_finished", "retrieve_evidence"),
        ("step_started", "fit_check"),
        ("step_finished", "fit_check"),
    ]
    assert events[3]["message"] == "Found 2 must-haves and 1 nice-to-haves."
    # One search call carrying every requirement (one embedding batch).
    assert world.searches == [["Python and Django", "PostgreSQL", "Docker"]]
    (report,) = world.reports
    # must: proven 1 + partial 0.5; nice: missing → 1.5 / 2.5
    assert report["run_id"] == run_id and report["score"] == 60
    assert [r["status"] for r in report["requirements"]] == ["proven", "partial", "missing"]
    final = await graph.aget_state(config)
    assert final.next == ("draft_resume",) and final.values["decision"] == "yes"
    assert [task for task, _, _ in llm.calls] == ["parse_job", "fit_check"]


async def test_an_already_parsed_job_skips_parsing(world: World) -> None:
    world.parsed = ParsedJob.model_validate(PARSED).model_dump(mode="json")
    llm = FakeLLM({"fit_check": [FIT]})
    graph = compile_graph(llm)
    state, config = start(uuid.uuid4())
    events, _ = await drive(graph, state, config)
    assert "parse_job" not in {e["step"] for e in events}
    assert [task for task, _, _ in llm.calls] == ["fit_check"]


@pytest.mark.parametrize(
    ("answer", "decision", "after"), [("yes", "yes", ("draft_resume",)), ("no", "no", ())]
)
async def test_a_blocking_knockout_pauses_for_the_user(
    world: World, answer: str, decision: str, after: tuple[str, ...]
) -> None:
    llm = FakeLLM({"parse_job": [{**PARSED, "min_years": 4}], "fit_check": [FIT]})
    graph = compile_graph(llm)
    state, config = start(uuid.uuid4())
    _, interrupts = await drive(graph, state, config)
    (asked,) = interrupts
    assert asked["kind"] == "knockout_confirm"
    assert asked["question"] == "This job asks for 4+ years. Prepare anyway?"
    assert asked["knockouts"] == [
        {"type": "experience", "detail": "Asks for 4+ years; you have 1.", "severity": "block"}
    ]
    # The fit report is saved before the question, with the score capped at 40.
    assert world.reports[0]["score"] == 40
    paused = await graph.aget_state(config)
    assert paused.next == ("knockout_gate",)

    events, interrupts = await drive(graph, Command(resume=answer), config)
    assert interrupts == []
    assert events[-1]["step"] == "knockout_gate"
    final = await graph.aget_state(config)
    assert final.next == after and final.values["decision"] == decision
    assert [task for task, _, _ in llm.calls] == ["parse_job", "fit_check"]  # nothing redone


async def test_no_evidence_stops_the_run_with_a_clear_message(world: World) -> None:
    world.evidence_count = 0
    graph = compile_graph(FakeLLM())
    state, config = start(uuid.uuid4())
    with pytest.raises(RunFailure, match="no evidence yet"):
        await drive(graph, state, config)


async def test_a_post_with_no_requirements_stops_the_run(world: World) -> None:
    graph = compile_graph(FakeLLM({"parse_job": [{"title": "Mystery role"}]}))
    state, config = start(uuid.uuid4())
    with pytest.raises(RunFailure, match="any requirements"):
        await drive(graph, state, config)


async def test_fake_mode_defaults_run_end_to_end(world: World) -> None:
    graph = compile_graph(FakeLLM(defaults=fake_defaults()))
    state, config = start(uuid.uuid4())
    events, _ = await drive(graph, state, config)
    assert events[-1]["step"] == "fit_check"
    assert world.reports and 0 <= world.reports[0]["score"] <= 100
