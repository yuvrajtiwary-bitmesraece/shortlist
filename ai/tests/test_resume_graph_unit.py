# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The agent past the knockout gate (spec 3.6 nodes 6-13), with an in-memory checkpointer
and stubbed data access: who may tailor, the draft → verify → critic loop, the review
interrupt, unproven edits, the PDF upload and a retry after a failed upload, and the
messages written after approval. The Postgres version of the happy path is in
test_runs_db.py (CI)."""

import asyncio
import hashlib
import io
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel
from pypdf import PdfReader

from shortlist_ai.graphs.application import graph as graph_module
from shortlist_ai.graphs.application.deps import Deps, RunFailure
from shortlist_ai.llm import FakeLLM, LLMRateLimited, Task, fake_defaults
from shortlist_ai.outreach import drafts as outreach_drafts
from shortlist_ai.resumes import store as resume_store
from shortlist_ai.resumes.content import items, iter_bullets
from shortlist_ai.settings import Settings
from shortlist_ai.storage import NOT_CONFIGURED, MissingStorage, Storage, StorageError

from . import resume_data
from .test_graph_unit import FIT, PARSED, World, drive, world  # noqa: F401

VERSION_ID = uuid.UUID("00000000-0000-7000-8000-0000000000f1")


@dataclass
class Resumes:
    drafts: list[dict[str, Any]] = field(default_factory=list)
    approved: list[dict[str, Any]] = field(default_factory=list)
    prepared: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    outreach: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def resumes(monkeypatch: pytest.MonkeyPatch, world: World) -> Resumes:  # noqa: F811
    state = Resumes()

    async def material(_db: Any, _user: uuid.UUID) -> dict[str, Any]:
        return resume_data.material()

    async def header(_db: Any, _user: uuid.UUID, _upload: str | None) -> resume_store.Header:
        return resume_data.header()

    async def save_draft(_db: Any, **kwargs: Any) -> uuid.UUID:
        state.drafts.append(kwargs)
        return VERSION_ID

    async def approve(_db: Any, **kwargs: Any) -> tuple[uuid.UUID, str]:
        state.approved.append(kwargs)
        return VERSION_ID, kwargs["share_token"]

    async def mark_prepared(_db: Any, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
        state.prepared.append((user_id, job_id))

    monkeypatch.setattr(resume_store, "material", material)
    monkeypatch.setattr(resume_store, "header", header)
    monkeypatch.setattr(resume_store, "save_draft", save_draft)
    monkeypatch.setattr(resume_store, "approve", approve)

    async def sender(_db: Any, _user: uuid.UUID, _job: uuid.UUID) -> outreach_drafts.Sender:
        return outreach_drafts.Sender(
            name="Asha Verma",
            links={"linkedin": "https://linkedin.com/in/asha"},
            brief="SDE Intern @Ledgerly",
            job_url="https://jobs.example.com/42",
        )

    async def replace(_db: Any, **kwargs: Any) -> None:
        state.outreach.append(kwargs)

    monkeypatch.setattr(resume_store, "mark_prepared", mark_prepared)
    monkeypatch.setattr(outreach_drafts, "sender", sender)
    monkeypatch.setattr(outreach_drafts, "replace", replace)
    return state


class MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, body: bytes, content_type: str) -> None:
        self.objects[key] = (body, content_type)


def compile_graph(
    llm: FakeLLM,
    storage: Storage | None = None,
    settings: Settings | None = None,
    saver: InMemorySaver | None = None,
) -> Any:
    deps = Deps(None, llm, None, storage or MemoryStorage(), settings)  # type: ignore[arg-type]
    return graph_module.build(deps).compile(checkpointer=saver or InMemorySaver())


def start(billing: str = "owner") -> tuple[dict[str, str], Any]:
    run_id = uuid.uuid4()
    state = {
        "run_id": str(run_id),
        "user_id": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
        "billing": billing,
    }
    return state, {"configurable": {"thread_id": str(run_id)}}


def tasks(llm: FakeLLM) -> list[str]:
    return [task for task, _, _ in llm.calls]


async def test_an_owner_gets_a_reviewed_one_page_pdf(world: World, resumes: Resumes) -> None:  # noqa: F811
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    storage = MemoryStorage()
    graph = compile_graph(llm, storage)
    state, config = start()
    events, interrupts = await drive(graph, state, config)

    steps = [(e["type"], e["step"]) for e in events][8:]  # after the fit check
    assert steps == [
        ("step_started", "draft_resume"),
        ("step_finished", "draft_resume"),
        ("step_started", "verify_claims"),
        ("step_finished", "verify_claims"),
        ("progress", "critic"),
        ("step_finished", "prepare_review"),
    ]
    assert events[9]["message"] == "Picked 5 lines for this job; reworded 1."
    assert events[11]["message"] == "Every line is backed by your evidence."
    (asked,) = interrupts
    assert asked == {
        "kind": "review",
        "step": "human_review",
        "question": "Check each line, then approve your resume.",
        "resume_version_id": str(VERSION_ID),
        "warnings": {},
        "decisions": {},
    }
    (saved,) = resumes.drafts
    assert saved["run_id"] == uuid.UUID(state["run_id"])
    assert [b["change"] for i in items(saved["content"], "experience") for b in i["bullets"]] == [
        "none",
        "edited",
        "none",
    ]
    assert tasks(llm) == ["parse_job", "fit_check", "draft_resume", "verify_claims"]
    # Contact details never reach the model.
    for _, system, user in llm.calls:
        assert "Asha" not in user and "asha@example.com" not in user and "Asha" not in system

    events, interrupts = await drive(graph, Command(resume={"decisions": {}}), config)
    assert interrupts == []
    assert [(e["step"], e["message"]) for e in events] == [
        ("human_review", "You approved your resume."),
        ("render_pdf", "Making your one-page PDF…"),
        ("render_pdf", "Your one-page PDF is ready."),
        ("draft_outreach", "Writing your messages…"),
        ("draft_outreach", "Your connection note, referral request and cold email are ready."),
    ]
    key = f"{state['user_id']}/{VERSION_ID}/Asha_Verma_Backend_Engineer.pdf"
    body, content_type = storage.objects[key]
    assert content_type == "application/pdf" and len(PdfReader(io.BytesIO(body)).pages) == 1
    (approved,) = resumes.approved
    assert approved["pdf_path"] == key and approved["pages"] == 1
    assert approved["pdf_sha256"] == hashlib.sha256(body).hexdigest()
    assert len(approved["share_token"]) == 22
    assert resumes.prepared == [(uuid.UUID(state["user_id"]), uuid.UUID(state["job_id"]))]
    final = await graph.aget_state(config)
    assert final.next == () and final.values["done_message"] == graph_module.READY
    assert tasks(llm) == ["parse_job", "fit_check", "draft_resume", "verify_claims", "why_me"]

    # The messages: written by finalize, with the share link and a checked "why me" line.
    (written,) = resumes.outreach
    assert written["run_id"] == uuid.UUID(state["run_id"])
    note, referral, email = written["drafts"]
    link = f"http://localhost:8000/r/{approved['share_token']}"
    assert [d["kind"] for d in written["drafts"]] == [
        "connection_note",
        "referral_request",
        "cold_email",
    ]
    assert note["body"] == (
        "Hi there, I've applied for the Backend Engineer role. SDE Intern @Ledgerly. "
        "Would you consider my profile?"
    )  # the stub job has no company or location
    assert note["char_count"] <= 200 and note["meta"]["shortened"] == []
    assert "Job ID" not in referral["body"] and referral["body"].endswith(f"Resume: {link}")
    assert email["subject"] == "Backend Engineer application — Asha Verma"
    assert email["meta"]["why_me"] and email["meta"]["word_count"] <= 120
    assert "the details are in my resume." in email["body"] and link in email["body"]
    why_me_prompt = llm.calls[-1][2]
    assert "Asha" not in why_me_prompt and "linkedin" not in why_me_prompt


async def test_a_failed_why_me_line_still_gives_messages(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    llm = FakeLLM(
        {"parse_job": [PARSED], "fit_check": [FIT], "why_me": [LLMRateLimited()]},
        defaults=fake_defaults(),
    )
    graph = compile_graph(llm)
    state, config = start()
    await drive(graph, state, config)
    events, _ = await drive(graph, Command(resume={"decisions": {}}), config)
    assert ("warning", 'Our AI couldn\'t write the "why me" line this time.') in [
        (e["type"], e["message"]) for e in events
    ]
    (written,) = resumes.outreach
    email = written["drafts"][2]
    assert not email["meta"]["why_me"]
    assert "I've applied for the Backend Engineer role.\n\nSDE Intern @Ledgerly" in email["body"]
    final = await graph.aget_state(config)
    assert final.values["done_message"] == graph_module.READY


@pytest.mark.parametrize("billing", ["trial", "own_key", "owner"])
async def test_every_billing_goes_on_to_the_review(
    world: World,  # noqa: F811
    resumes: Resumes,
    billing: str,
) -> None:
    """Who pays is settled before the run starts (quota.py); the graph doesn't care."""
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    graph = compile_graph(llm)
    state, config = start(billing=billing)
    _, interrupts = await drive(graph, state, config)
    assert [i["kind"] for i in interrupts] == ["review"]
    assert len(resumes.drafts) == 1


def _bad_draft() -> dict[str, Any]:
    return {
        "entries": [
            {
                "id": "x1",
                "bullets": [
                    {"source": "e1"},
                    {"source": "e2", "text": "Cut ledger API latency by 60% with Kafka"},
                ],
            }
        ],
        "skills": ["Python"],
    }


async def test_an_unsupported_line_is_redrafted_until_a_redraft_fixes_nothing(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    llm = FakeLLM(
        {"parse_job": [PARSED], "fit_check": [FIT], "draft_resume": [_bad_draft()] * 3},
        defaults=fake_defaults(),
    )
    graph = compile_graph(llm)
    state, config = start()
    events, interrupts = await drive(graph, state, config)
    # The first draft and one redraft, which came back with the same claim: a third
    # draft isn't asked for. The deterministic check catches the claim, so the model
    # check never runs.
    assert tasks(llm) == ["parse_job", "fit_check", "draft_resume", "draft_resume"]
    redrafts = [e for e in events if e["message"].startswith("Rewriting the lines")]
    assert len(redrafts) == 1
    second_prompt = llm.calls[3][2]
    assert "<feedback>" in second_prompt
    assert '"60%" isn\'t in the evidence it cites.' in second_prompt
    assert '"Kafka" isn\'t in the evidence it cites.' in second_prompt
    assert [i["kind"] for i in interrupts] == ["review"]
    (saved,) = resumes.drafts
    _, b2, _ = items(saved["content"], "experience")[0]["bullets"]  # e3 kept as written
    assert b2["text"] == b2["original_text"] and b2["change"] == "none"
    assert b2["note"].startswith('We kept your original line: "60%"')


async def test_redrafts_go_on_while_each_one_fixes_something(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    worse = _bad_draft()
    worse["entries"][0]["bullets"][0]["text"] = "Built REST APIs in Rust for 9,000 merchants"
    llm = FakeLLM(
        {
            "parse_job": [PARSED],
            "fit_check": [FIT],
            "draft_resume": [worse, _bad_draft(), _bad_draft()],
        },
        defaults=fake_defaults(),
    )
    graph = compile_graph(llm)
    state, config = start()
    await drive(graph, state, config)
    # Two bad lines, then one: that redraft helped, so the last one allowed runs too.
    assert tasks(llm).count("draft_resume") == graph_module.MAX_DRAFTS


async def test_an_unproven_edit_is_asked_about_before_the_pdf(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    storage = MemoryStorage()
    graph = compile_graph(llm, storage)
    state, config = start()
    await drive(graph, state, config)

    decisions = {
        "b1": {"action": "edit", "text": "Built Kafka pipelines for 2,000 merchants"},
        "b4": {"action": "remove"},
    }
    events, interrupts = await drive(graph, Command(resume={"decisions": decisions}), config)
    (asked,) = interrupts
    assert asked["question"] == "Some of your edits aren't in your sources. Keep them anyway?"
    assert asked["warnings"] == {"b1": ['"Kafka" isn\'t in the evidence it cites.']}
    assert asked["decisions"] == decisions  # the review screen restores them
    assert events[0]["message"] == "1 edit(s) name something your evidence doesn't. Check them."
    assert storage.objects == {} and resumes.approved == []

    answer = {"decisions": decisions, "confirm_unproven": True}
    _, interrupts = await drive(graph, Command(resume=answer), config)
    assert interrupts == []
    (approved,) = resumes.approved
    (job,) = items(approved["content"], "experience")
    assert job["bullets"][0]["text"] == "Built Kafka pipelines for 2,000 merchants"
    assert job["bullets"][0]["change"] == "edited_by_you"
    (project,) = items(approved["content"], "projects")
    assert [b["id"] for b in project["bullets"]] == ["b5"]


async def test_a_failed_upload_retries_from_the_pdf_step(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    saver = InMemorySaver()
    graph = compile_graph(llm, MissingStorage(), saver=saver)
    state, config = start()
    await drive(graph, state, config)
    with pytest.raises(RunFailure) as caught:
        await drive(graph, Command(resume={"decisions": {}}), config)
    assert caught.value.message == NOT_CONFIGURED
    assert (await graph.aget_state(config)).next == ("render_pdf",)

    storage = MemoryStorage()
    retry = compile_graph(llm, storage, saver=saver)
    events, _ = await drive(retry, None, config)
    assert [e["step"] for e in events] == ["render_pdf"] * 2 + ["draft_outreach"] * 2
    assert len(storage.objects) == 1 and len(resumes.approved) == 1
    # The line was asked for beside the PDF that failed, and again beside the retry.
    asked = ["parse_job", "fit_check", "draft_resume", "verify_claims", "why_me", "why_me"]
    assert tasks(llm) == asked


async def test_the_why_me_line_is_asked_for_while_the_pdf_is_made(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    asking = asyncio.Event()

    class Asking(FakeLLM):
        async def structured[M: BaseModel](
            self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
        ) -> Any:
            if task == "why_me":
                asking.set()
            return await super().structured(
                task, schema, system, user, max_output_tokens=max_output_tokens
            )

    class Uploading(MemoryStorage):
        async def put(self, key: str, body: bytes, content_type: str) -> None:
            # One after the other, the line would wait for this upload: it never comes.
            await asyncio.wait_for(asking.wait(), 5)
            await super().put(key, body, content_type)

    llm = Asking({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    storage = Uploading()
    graph = compile_graph(llm, storage)
    state, config = start()
    await drive(graph, state, config)
    await drive(graph, Command(resume={"decisions": {}}), config)
    assert len(storage.objects) == 1
    assert tasks(llm).count("why_me") == 1  # the messages step used the line it got
    (written,) = resumes.outreach
    assert written["drafts"][2]["meta"]["why_me"]


async def test_a_storage_error_message_reaches_the_user(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    class Refusing:
        async def put(self, key: str, body: bytes, content_type: str) -> None:
            raise StorageError()

    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    graph = compile_graph(llm, Refusing())
    state, config = start()
    await drive(graph, state, config)
    with pytest.raises(RunFailure, match="couldn't save your PDF"):
        await drive(graph, Command(resume={"decisions": {}}), config)
    assert resumes.approved == []


def _lines(**texts: str) -> dict[str, Any]:
    def bullets(*ids: str) -> list[dict[str, str]]:
        return [{"source": i, "text": texts[i]} for i in ids if i in texts]

    entries = [
        {"id": "x1", "bullets": bullets("e1", "e2", "e3")},
        {"id": "x2", "bullets": bullets("e4", "e5")},
    ]
    return {"entries": entries, "skills": ["Python"]}


async def test_a_redraft_worse_than_the_draft_before_it_is_thrown_away(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    good = "Built Django REST APIs for a payments ledger serving 2,000 merchants"
    first = _lines(e1=good, e3="Raised test coverage from 55% to 95% with pytest suites")
    second = _lines(
        e1="Built Django REST APIs on Kafka for a payments ledger serving 2,000 merchants",
        e2="Cut ledger API p95 latency by 57% with PostgreSQL indexes",
        e3="Raised test coverage from 55% to 85% with pytest suites",
        e4="Built a Python command-line ledger with SQLite and Redis storage",
    )
    fine = {"bullets": [{"id": f"b{n}", "supported": True} for n in range(1, 6)]}
    script: dict[Task, list[Any]] = {
        "parse_job": [PARSED],
        "fit_check": [FIT],
        "draft_resume": [first, second],
        "verify_claims": [fine, fine],
    }
    llm = FakeLLM(script, defaults=fake_defaults())
    state, config = start()
    events, _ = await drive(compile_graph(llm), state, config)
    assert tasks(llm).count("draft_resume") == 2
    assert "The first wording was better, so we kept it." in [e["message"] for e in events]
    (saved,) = resumes.drafts
    texts = {b["source_id"]: b["text"] for _, _, b in iter_bullets(saved["content"])}
    assert good in texts.values()
    assert not any("Kafka" in t or "Redis" in t or "57%" in t for t in texts.values())


async def test_keep_them_anyway_covers_only_what_was_shown(
    world: World,  # noqa: F811
    resumes: Resumes,
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]}, defaults=fake_defaults())
    graph = compile_graph(llm)
    state, config = start()
    await drive(graph, state, config)

    async def approve(confirm: bool, **edits: str) -> list[Any]:
        decisions = {b: {"action": "edit", "text": text} for b, text in edits.items()}
        answer = {"decisions": decisions, "confirm_unproven": confirm}
        return (await drive(graph, Command(resume=answer), config))[1]

    ((asked),) = await approve(False, b1="Led 12 engineers")
    assert list(asked["warnings"]) == ["b1"]
    (asked,) = await approve(True, b1="Led 12 engineers", b2="Saved 88 crore")
    assert sorted(asked["warnings"]) == ["b1", "b2"] and not resumes.approved
    assert await approve(True, b1="Led 12 engineers", b2="Saved 88 crore") == []
    assert len(resumes.approved) == 1
