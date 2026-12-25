# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Realistic input that once went wrong (bug hunt, 2026-12-25)."""

import asyncio
import io
import uuid
from types import SimpleNamespace
from typing import Any

import langgraph.checkpoint.postgres.aio as postgres_saver
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pypdf import PdfReader

from shortlist_ai.graphs.application.deps import Deps
from shortlist_ai.jobs.knockouts import ProfileFacts, knockouts
from shortlist_ai.jobs.schema import ParsedJob
from shortlist_ai.llm import FakeLLM, fake_defaults
from shortlist_ai.outreach import answers, why_me
from shortlist_ai.outreach.templates import (
    NOTE_LIMIT,
    brief_cuts,
    connection_note,
    defaults,
    values,
)
from shortlist_ai.pdf import renderer
from shortlist_ai.runs import runner, store
from shortlist_ai.settings import Settings
from shortlist_ai.verify.checks import bullet_problems
from shortlist_ai.verify.critic import starts_with_action_verb
from shortlist_ai.verify.terms import numbers_in

from . import resume_data
from .test_graph_unit import FIT, PARSED, World, world  # noqa: F401
from .test_resume_graph_unit import MemoryStorage, Resumes, resumes  # noqa: F401

# --- Numbers and tools in a line -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Saved Rs.50,000 a month", 50_000),
        ("Saved Rs. 50,000 a month", 50_000),
        ("Saved Rs50,000 a month", 50_000),
        ("Saved INR50,000 a month", 50_000),
        ("Raised Rs.1.5 lakh", 150_000),
        ("Ranked No.1 in the batch", 1),
    ],
)
def test_an_amount_written_after_a_full_stop_is_read(text: str, value: float) -> None:
    assert [n.value for n in numbers_in(text)] == [value]


def test_a_changed_rupee_amount_is_caught_and_a_true_one_kept() -> None:
    evidence = ["Saved Rs.50,000 a month by moving jobs to spot instances"]
    assert bullet_problems("Saved Rs.90,000 a month by moving jobs to spot instances", evidence)
    assert not bullet_problems("Saved ₹50,000 a month by moving jobs to spot instances", evidence)


def test_a_hidden_link_is_not_a_number() -> None:
    assert numbers_in("Published at [URL_5], version 1.2.3") == numbers_in("version 1.2.3")
    assert bullet_problems("Led 5 engineers", ["Led engineers, see [URL_5]"])


@pytest.mark.parametrize(
    ("evidence", "line"),
    [
        ("Dockerized two services", "Shipped two services with Docker"),
        ("Wrote the matcher in C++17", "Wrote the matcher in C++"),
        ("Ported the batch job to Java8", "Ported the batch job to Java"),
        ("Built the API with Node JS", "Built the API with Node.js"),
        ("Built the site in Next JS", "Built the site in Next.js"),
        ("Trained a model with scikit learn", "Trained a model with scikit-learn"),
    ],
)
def test_another_spelling_of_the_same_tool_is_fine(evidence: str, line: str) -> None:
    assert not bullet_problems(line, [evidence])


@pytest.mark.parametrize(
    "line",
    [
        "Used Redis to cache search results",
        "Fine-tuned a diffusion model on 10k images",
        "Took over the billing service",
        "Made the nightly import idempotent",
        "Load-tested the checkout API",
        "Co-founded the robotics club",
        "Kept uptime at 99.9% for 6 months",
        "Gave 12 talks on Python",
        "Broke a monolith into 6 services",
        "Stood up a CI pipeline in 2 days",
        "Successfully migrated 3 services to Kubernetes",
        "Single-handedly built the mobile app",
        "End-to-end tested the payment flow",
        "A/B tested 4 layouts",
        "Also wrote the docs",
    ],
)
def test_these_are_action_verbs(line: str) -> None:
    assert starts_with_action_verb(line)


@pytest.mark.parametrize("line", [
    "Full-stack developer", "End-to-end pipeline", "The service", "Early stage startup",
    "Currently leading a team of 4", "Full-stack development of a portal",
])  # fmt: skip
def test_these_are_not(line: str) -> None:
    assert not starts_with_action_verb(line)


# --- Messages --------------------------------------------------------------------------


def _note(**given: str) -> str:
    base = {"my_name": "Asha", "company": "Acme", "role": "Backend Intern", "brief": "SDE Intern"}
    made = connection_note(defaults()["connection_note"], values(**{**base, **given}), premium=True)
    return made.body


@pytest.mark.parametrize("where", ["Remote", "Remote, India", "Hybrid - Pune", "Work from home"])
def test_remote_is_not_a_place(where: str) -> None:
    assert _note(location=where) == _note(location="")
    assert "Pune" in _note(location="Pune")


@pytest.mark.parametrize("company", ["Dr. Reddy's", "BYJU'S", "Moody’s"])
def test_a_company_that_ends_in_s_gets_no_second_one(company: str) -> None:
    note = _note(company=company)
    assert f"{company} Backend Intern role" in note
    assert f"{company}'s" not in note


def test_a_shortened_brief_never_ends_mid_phrase() -> None:
    brief = "Final-year B.Tech student @ Vellore Institute of Technology and Science in Chennai"
    cuts = brief_cuts(brief)
    assert "Final-year B.Tech student @ Vellore Institute" in cuts
    assert "Final-year B.Tech student" in cuts
    for text in cuts:
        assert text.rsplit(" ", 1)[-1] not in ("of", "and", "in", "@"), text
    note = connection_note(
        defaults()["connection_note"],
        values(my_name="Asha", company="Acme", role="Backend Intern", brief=brief),
        premium=False,
    )
    assert len(note.body) <= NOTE_LIMIT


# --- The "why me" line and application answers -----------------------------------------


def test_a_hidden_link_stays_out_of_messages_and_answers() -> None:
    texts = {"id1": "Published a ledger CLI ([URL_1]) that has 120 stars"}
    prompt = why_me.user_prompt({}, [], {"id1": "e1"}, texts)
    assert "e1: Published a ledger CLI that has 120 stars" in prompt
    line = why_me.WhyMe(line="I published a ledger CLI at [URL_1] with 120 stars", cites=["e1"])
    assert "[URL" not in why_me.check(line, {"id1": "e1"}, texts).text

    question = "What have you built?"
    found = answers.Found([["id1"]], texts, {"id1": "e1"})
    assert "[URL" not in answers.user_prompt({}, [question], found)
    draft = answers.DraftAnswer(id="q1", answer="A ledger CLI [URL_1].", cites=["e1"])
    (answer,) = answers.check(answers.DraftAnswers(answers=[draft]), [question], found)
    assert answer.answer == "A ledger CLI."


@pytest.mark.parametrize(
    ("question", "least", "most"),
    [
        ("Why us? Minimum 100 words.", 100, 150),
        ("Why us? (at least 100 words)", 100, 150),
        ("Why us? (100 words minimum)", 100, 150),
        ("Why us? Write 100 words or more.", 100, 150),
        ("Why us? Minimum 50 words, maximum 200 words.", 0, 200),
        ("Why us? Maximum 100 words.", 0, 100),
        ("Why us? 100-150 words.", 0, 150),
    ],
)
def test_a_minimum_is_not_a_maximum(question: str, least: int, most: int) -> None:
    limit = answers.limit_for(question)
    assert (limit.least, limit.words) == (least, most)
    text = answers.user_prompt({}, [question], answers.Found([[]], {}, {}))
    assert (f"at least {least} and at most {most} words" in text) == bool(least)


# --- Deal-breakers and the PDF ---------------------------------------------------------


def test_noida_is_in_delhi_ncr() -> None:
    def places(mine: str, *cities: str) -> list[str]:
        job = ParsedJob(work_mode="onsite", cities=list(cities))
        return [k.type for k in knockouts(job, ProfileFacts(2, mine, ""))]

    assert places("Noida, India", "Delhi NCR") == []
    assert places("Gurgaon", "Delhi/NCR") == []
    assert places("Pune", "Delhi NCR") == ["location"]


def test_emoji_and_icon_characters_leave_no_empty_box() -> None:
    line = "Shipped \U0001f680 the \uf09b tracker\ufe0f"
    bullet = {"id": "b1", "text": line, "evidence_ids": [], "original_text": line}
    item = {"entry_id": "1", "org": "Acme", "title": "Intern", "bullets": [bullet]}
    content = {"sections": [{"kind": "experience", "items": [item]}]}
    header = resume_data.header()
    page = PdfReader(io.BytesIO(renderer.render(content, header, "").pdf)).pages[0]
    assert "Shipped the tracker" in " ".join(page.extract_text().split())


# --- Runs ------------------------------------------------------------------------------


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The run's rows in memory; `fail_on` makes the next such event's write fail once."""
    kept = SimpleNamespace(events=[], finished=[], fail_on="")
    saver = InMemorySaver()
    monkeypatch.setattr(postgres_saver, "AsyncPostgresSaver", lambda _pool: saver)

    async def last_event_seq(*_: Any) -> int:
        return len(kept.events)

    async def insert_event(_db: Any, _run: Any, _seq: int, type_: str, *_rest: Any) -> None:
        if type_ == kept.fail_on:
            kept.fail_on = ""
            raise RuntimeError("the database went away")
        kept.events.append(type_)

    async def finish_segment(_db: Any, _run: Any, status: str, *_: Any, **__: Any) -> None:
        kept.finished.append(status)

    async def fit_reported(*_: Any) -> bool:
        return True

    monkeypatch.setattr(store, "last_event_seq", last_event_seq)
    monkeypatch.setattr(store, "insert_event", insert_event)
    monkeypatch.setattr(store, "finish_segment", finish_segment)
    monkeypatch.setattr(store, "fit_reported", fit_reported)
    return kept


class _Pool:
    async def pool(self) -> None:
        return None


async def test_a_run_whose_last_write_failed_only_writes_it_again(
    world: World,  # noqa: F811
    resumes: Resumes,  # noqa: F811
    rows: SimpleNamespace,
) -> None:
    llm = FakeLLM({}, defaults={**fake_defaults(), "parse_job": PARSED, "fit_check": FIT})
    settings = Settings(_env_file=None, ai_jwt_secret="x" * 40)
    run_id = uuid.uuid4()
    initial = runner.initial_state(run_id, uuid.uuid4(), uuid.uuid4(), "trial")

    async def segment(graph_input: Any) -> str:
        deps = Deps(_Pool(), runner.CountingLLM(llm), None, MemoryStorage(), settings)  # type: ignore[arg-type]
        await runner._execute(deps, settings, run_id, graph_input, initial, asyncio.Queue())
        return str(rows.finished[-1])

    assert await segment(initial) == "awaiting_input"
    rows.fail_on = "completed"
    assert await segment(Command(resume={"decisions": {}})) == "failed"
    assert len(resumes.approved) == 1
    calls = len(llm.calls)
    assert await segment(None) == "completed"
    assert len(llm.calls) == calls, "a finished run was started over"
    assert len(resumes.approved) == 1
