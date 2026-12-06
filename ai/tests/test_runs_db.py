"""Runs end to end against a real Postgres with web's schema and LangGraph's checkpoint
tables (spec 9): parse once, stream a run, pause at the knockout gate, resume from a
fresh app (a new process as far as the run can tell), retry a failure from its
checkpoint, one active run per user, no access to other users' jobs or runs, and an
admin's run through the resume review to an approved one-page PDF and its messages.

The LLM is scripted (FakeLLM) and embeddings are FakeEmbedder; everything else is real.
"""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from shortlist_ai.app import create_app
from shortlist_ai.db import Database
from shortlist_ai.embed.embedder import FakeEmbedder
from shortlist_ai.embed.store import embed_pending
from shortlist_ai.graphs.application.graph import NOT_YET, READY
from shortlist_ai.llm import FakeLLM, Generation, LLMError, Task
from shortlist_ai.settings import Settings
from shortlist_ai.setup_db import setup

from .conftest import SECRET, bearer, make_token, service_headers

pytestmark = pytest.mark.integration

DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgres://postgres:postgres@localhost:5432/shortlist"
)
BULLETS = [
    "Built an order-tracking API in Django REST Framework serving 2,000 daily users",
    "Reduced nightly ETL runtime by 35% by batching upsert queries in PostgreSQL",
    "Wrote pytest suites and a GitHub Actions pipeline for the payments service",
]
PARSED: dict[str, Any] = {
    "title": "Backend Engineer",
    "company": "Northwind Labs",
    "location": "Bengaluru",
    "must_have": [
        {"text": "REST APIs with Django", "skills": ["Django"]},
        {"text": "PostgreSQL", "skills": ["PostgreSQL"]},
    ],
    "nice_to_have": [{"text": "Kafka", "skills": ["Kafka"]}],
}
FIT: dict[str, Any] = {
    "requirements": [
        {"id": "r1", "status": "proven", "evidence": ["e1"], "note": "Built a DRF API."},
        {"id": "r2", "status": "partial", "evidence": ["e2"]},
        {"id": "r3", "status": "missing", "evidence": []},
    ],
    "summary": "Strong Django match.",
    "recommendation": "apply",
}


@pytest.fixture
async def db() -> AsyncIterator[Database]:
    await setup(DB_URL, None)  # idempotent: LangGraph records its migrations
    database = Database(DB_URL, sslmode=None)
    yield database
    await database.close()


async def _execute(db: Database, statement: str, *params: Any) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        cursor = await conn.execute(statement, params)
        return await cursor.fetchall() if cursor.description else []


async def _insert_user(db: Database, years: float = 1, staff: bool = False) -> uuid.UUID:
    user_id = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO accounts_user (id, password, is_superuser, first_name, last_name, email,
               is_staff, is_active, date_joined)
           VALUES (%s, '', false, '', '', %s, %s, true, now())""",
        user_id,
        f"{user_id}@example.com",
        staff,
    )
    await _execute(
        db,
        """INSERT INTO profiles (user_id, full_name, contact_email, phone_enc, city, links,
               college_name, college_canonical, college_linkedin_url, degree, field, grad_year,
               years_experience, skills, github_username, brief_line, linkedin_premium,
               templates, followup_days, auto_prepare, auto_prepare_min_score, trial_runs_left,
               onboarding_state, is_demo, created_at, updated_at)
           VALUES (%s, '', '', '', 'Bengaluru', '{}', '', '', '', 'B.Tech', '', NULL, %s,
               '{}', '', '', false, '{}', '{}', false, 70, 2, 'done', false, now(), now())""",
        user_id,
        years,
    )
    return user_id


async def _insert_evidence(db: Database, user_id: uuid.UUID) -> None:
    for i, text in enumerate(BULLETS):
        await _execute(
            db,
            """INSERT INTO evidence_items (id, user_id, source, source_ref, text, url,
                   embedding_model, created_at)
               VALUES (%s, %s, 'resume_bullet', %s, %s, '', '', now())""",
            uuid.uuid4(),
            user_id,
            f"Experience › Test › bullet {i + 1}",
            text,
        )
    async with db.connection() as conn:
        await embed_pending(conn, FakeEmbedder(), user_id)


async def _insert_job(db: Database, owner: uuid.UUID) -> uuid.UUID:
    job_id = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO jobs (id, source, owner_id, title, company, company_domain,
               company_linkedin_url, location_raw, url, description, description_sha256,
               parsed_model, created_at)
           VALUES (%s, 'paste', %s, '', '', '', '', '', '', %s, %s, '', now())""",
        job_id,
        owner,
        "Backend Engineer at Northwind Labs. Must have Django and PostgreSQL.",
        uuid.uuid4().hex * 2,
    )
    await _execute(
        db,
        """INSERT INTO user_jobs (id, user_id, job_id, origin, status, created_at)
           VALUES (%s, %s, %s, 'paste', 'new', now())""",
        uuid.uuid4(),
        owner,
        job_id,
    )
    return job_id


async def _insert_entry(db: Database, user_id: uuid.UUID) -> None:
    """One job with the three bullets as its own lines, as a confirmed resume leaves it."""
    entry_id = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO profile_entries (id, user_id, kind, org, title, field, location,
               start_date, end_date, score, tech, url, sort_order, archived_at, created_at)
           VALUES (%s, %s, 'experience', 'Test Logistics', 'Backend Intern', '', 'Pune',
               'Jan 2025', 'Jun 2025', '', '{}', '', 0, NULL, now())""",
        entry_id,
        user_id,
    )
    for i, text in enumerate(BULLETS):
        await _execute(
            db,
            """INSERT INTO evidence_items (id, user_id, entry_id, source, source_ref, text, url,
                   embedding_model, created_at)
               VALUES (%s, %s, %s, 'resume_bullet', %s, %s, '', '', %s)""",
            uuid.uuid4(),
            user_id,
            entry_id,
            f"Experience › Test Logistics › bullet {i + 1}",
            text,
            datetime.now(UTC) + timedelta(seconds=i),  # resume order
        )
    await _execute(
        db,
        """UPDATE profiles SET full_name = 'Test Owner', contact_email = 'owner@example.com',
               skills = '{Python,Django,PostgreSQL}' WHERE user_id = %s""",
        user_id,
    )
    async with db.connection() as conn:
        await embed_pending(conn, FakeEmbedder(), user_id)


@pytest.fixture
async def world(db: Database) -> AsyncIterator[dict[str, uuid.UUID]]:
    alice, bob = await _insert_user(db), await _insert_user(db)
    owner = await _insert_user(db, staff=True)  # in ADMIN_EMAILS: may tailor
    await _insert_evidence(db, alice)
    await _insert_entry(db, owner)
    job = await _insert_job(db, alice)
    owner_job = await _insert_job(db, owner)
    yield {"alice": alice, "bob": bob, "job": job, "owner": owner, "owner_job": owner_job}
    users = [alice, bob, owner]
    runs = [
        r["id"] for r in await _execute(db, "SELECT id FROM runs WHERE user_id = ANY(%s)", users)
    ]
    threads = [str(r) for r in runs]
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        await _execute(db, f"DELETE FROM {table} WHERE thread_id = ANY(%s)", threads)  # noqa: S608
    await _execute(db, "DELETE FROM run_events WHERE run_id = ANY(%s)", runs)
    await _execute(db, "DELETE FROM outreach_drafts WHERE user_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM resume_versions WHERE run_id = ANY(%s)", runs)
    await _execute(db, "DELETE FROM fit_reports WHERE run_id = ANY(%s)", runs)
    await _execute(db, "DELETE FROM runs WHERE id = ANY(%s)", runs)
    await _execute(db, "DELETE FROM user_jobs WHERE user_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM jobs WHERE owner_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM evidence_items WHERE user_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM profile_entries WHERE user_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM profiles WHERE user_id = ANY(%s)", users)
    await _execute(db, "DELETE FROM accounts_user WHERE id = ANY(%s)", users)


def make_app(llm: Any, **overrides: Any) -> FastAPI:
    settings = Settings(
        _env_file=None,
        ai_jwt_secret=SECRET,
        database_url=DB_URL,
        database_sslmode=None,
        llm_mode="fake",
        **overrides,
    )
    app = create_app(settings)
    app.state.llm = llm
    app.state.embedder = FakeEmbedder()
    return app


async def post(
    app: FastAPI, path: str, body: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
            return await client.post(path, json=body, headers=headers, timeout=60)
    finally:
        if app.state.db is not None:
            await app.state.db.close()


def events(response: httpx.Response) -> list[tuple[str, dict[str, Any], int | None]]:
    out = []
    for block in response.text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.split("\n") if line and not line.startswith(":")
        )
        if fields:
            event_id = int(fields["id"]) if "id" in fields else None
            out.append((fields["event"], json.loads(fields["data"]), event_id))
    return out


def user_headers(user_id: uuid.UUID) -> dict[str, str]:
    return bearer(make_token(sub=str(user_id)))


async def run_row(db: Database, run_id: str) -> dict[str, Any]:
    (row,) = await _execute(db, "SELECT * FROM runs WHERE id = %s", uuid.UUID(run_id))
    return row


async def test_parse_endpoint_parses_once_and_returns_this_users_knockouts(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    llm = FakeLLM({"parse_job": [{**PARSED, "min_years": 4}]})
    body = {"job_id": str(world["job"]), "user_id": str(world["alice"])}
    first = await post(make_app(llm), "/v1/jobs/parse", body, service_headers())
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["cached"] is False and data["parsed"]["title"] == "Backend Engineer"
    assert data["knockouts"] == [
        {"type": "experience", "detail": "Asks for 4+ years; you have 1.", "severity": "block"}
    ]
    second = await post(make_app(llm), "/v1/jobs/parse", body, service_headers())
    assert second.json()["cached"] is True
    assert len(llm.calls) == 1  # parsed once, then read from the job
    (job,) = await _execute(
        db, "SELECT title, company, parsed_at FROM jobs WHERE id = %s", world["job"]
    )
    assert job["title"] == "Backend Engineer" and job["parsed_at"] is not None


async def test_parse_endpoint_hides_other_users_jobs(world: dict[str, uuid.UUID]) -> None:
    body = {"job_id": str(world["job"]), "user_id": str(world["bob"])}
    response = await post(make_app(FakeLLM()), "/v1/jobs/parse", body, service_headers())
    assert response.status_code == 404


async def test_a_run_streams_progress_and_stores_the_fit_report(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    response = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    stream = events(response)
    assert stream[0][0] == "run"
    run_id = stream[0][1]["run_id"]
    assert stream[-1] == ("end", {"status": "completed", "message": ""}, None)
    assert stream[-2][1]["message"] == NOT_YET  # a trial user: tailoring is admins-only
    stored = await _execute(
        db,
        "SELECT seq, type, message FROM run_events WHERE run_id = %s ORDER BY seq",
        uuid.UUID(run_id),
    )
    # Every streamed event is in run_events with the same sequence number.
    streamed = [(i, e, d["message"]) for e, d, i in stream if i is not None]
    assert [(r["seq"], r["type"], r["message"]) for r in stored] == streamed
    assert [r["seq"] for r in stored] == list(range(1, len(stored) + 1))
    row = await run_row(db, run_id)
    assert row["status"] == "completed" and row["finished_at"] is not None
    assert row["billing"] == "trial" and row["llm_calls"] == 2
    (report,) = await _execute(db, "SELECT * FROM fit_reports WHERE run_id = %s", uuid.UUID(run_id))
    assert report["score"] == 60 and report["recommendation"] == "apply"
    cited = report["requirements"][0]["evidence_ids"]
    owned = await _execute(
        db, "SELECT count(*) AS n FROM evidence_items WHERE user_id = %s AND id::text = ANY(%s)",
        world["alice"], cited,
    )  # fmt: skip
    assert cited and owned[0]["n"] == len(cited)  # cites only Alice's own evidence


@pytest.mark.parametrize(("answer", "status"), [("no", "cancelled"), ("yes", "completed")])
async def test_knockout_pauses_and_resumes_from_a_fresh_process(
    db: Database, world: dict[str, uuid.UUID], answer: str, status: str
) -> None:
    first = FakeLLM({"parse_job": [{**PARSED, "seniority": "senior"}], "fit_check": [FIT]})
    response = await post(
        make_app(first), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    stream = events(response)
    run_id = stream[0][1]["run_id"]
    asked = [d for e, d, _ in stream if e == "awaiting_input"]
    assert asked[0]["message"] == "This is a senior role. Prepare anyway?"
    assert asked[0]["data"]["kind"] == "knockout_confirm"
    assert stream[-1][1]["status"] == "awaiting_input"
    assert (await run_row(db, run_id))["status"] == "awaiting_input"

    # A brand-new app: new pool, new checkpointer, no memory of the first segment.
    second = FakeLLM()
    resumed = await post(
        make_app(second),
        f"/v1/runs/{run_id}/resume",
        {"decision": answer},
        user_headers(world["alice"]),
    )
    assert resumed.status_code == 200
    stream = events(resumed)
    assert stream[-1][1]["status"] == status
    assert second.calls == []  # nothing before the gate ran again
    row = await run_row(db, run_id)
    assert row["status"] == status and row["finished_at"] is not None
    (report,) = await _execute(
        db, "SELECT score FROM fit_reports WHERE run_id = %s", uuid.UUID(run_id)
    )
    assert report["score"] <= 40  # the fit report stays, capped by the deal-breaker


async def test_one_active_run_per_user_and_stale_runs_expire(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    stuck = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO runs (id, user_id, job_id, kind, billing, status, thread_id,
               trial_reserved, llm_calls, input_tokens, output_tokens, error_code,
               error_message, started_at, created_at)
           VALUES (%s, %s, %s, 'application', 'trial', 'running', %s, false, 0, 0, 0, '', '',
               now(), now())""",
        stuck,
        world["alice"],
        world["job"],
        str(stuck),
    )
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    busy = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    assert busy.status_code == 409
    assert "already have a run going" in busy.json()["detail"]

    await _execute(
        db, "UPDATE runs SET started_at = now() - interval '20 minutes' WHERE id = %s", stuck
    )
    fresh = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    assert fresh.status_code == 200
    expired = await run_row(db, str(stuck))
    assert expired["status"] == "failed" and expired["error_code"] == "stale"


async def test_other_users_cant_start_or_resume_alices_runs(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    bob = user_headers(world["bob"])
    started = await post(make_app(FakeLLM()), "/v1/runs", {"job_id": str(world["job"])}, bob)
    assert started.status_code == 404
    llm = FakeLLM({"parse_job": [{**PARSED, "min_years": 5}], "fit_check": [FIT]})
    response = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    run_id = events(response)[0][1]["run_id"]
    hijack = await post(make_app(FakeLLM()), f"/v1/runs/{run_id}/resume", {"decision": "yes"}, bob)
    assert hijack.status_code == 404
    assert (await run_row(db, run_id))["status"] == "awaiting_input"


async def test_a_failed_run_retries_from_its_checkpoint(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [LLMError()]})
    response = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    stream = events(response)
    run_id = stream[0][1]["run_id"]
    assert stream[-1][1] == {"status": "failed", "message": LLMError.message}
    row = await run_row(db, run_id)
    assert row["status"] == "failed" and row["error_message"] == LLMError.message

    retry_llm = FakeLLM({"fit_check": [FIT]})
    retried = await post(
        make_app(retry_llm), f"/v1/runs/{run_id}/resume", {}, user_headers(world["alice"])
    )
    assert events(retried)[-1][1]["status"] == "completed"
    assert [task for task, _, _ in retry_llm.calls] == ["fit_check"]  # parsing wasn't redone
    finished = await run_row(db, run_id)
    assert finished["status"] == "completed" and finished["error_message"] == ""
    finished_events = await _execute(
        db, "SELECT type FROM run_events WHERE run_id = %s ORDER BY seq", uuid.UUID(run_id)
    )
    assert "error" in [e["type"] for e in finished_events]  # the timeline keeps the failure


class SlowLLM:
    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        await asyncio.sleep(5)
        raise AssertionError("the segment should have timed out")


async def test_a_segment_that_runs_too_long_fails_with_try_again(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    app = make_app(SlowLLM(), run_segment_timeout_s=1)
    response = await post(
        app, "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    stream = events(response)
    assert stream[-1][1]["status"] == "failed"
    assert "took too long" in stream[-1][1]["message"]
    row = await run_row(db, stream[0][1]["run_id"])
    assert row["status"] == "failed" and row["error_code"] == "timeout"


class MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, body: bytes, content_type: str) -> None:
        self.objects[key] = (body, content_type)


DRAFT: dict[str, Any] = {
    "entries": [
        {
            "id": "x1",
            "bullets": [
                {
                    "source": "e2",
                    "text": "Cut nightly ETL runtime by 35% by batching PostgreSQL upserts",
                },
                {"source": "e1", "text": None},
                {"source": "e3", "text": None},
            ],
        }
    ],
    "skills": ["Django", "PostgreSQL", "pytest"],
}


async def test_an_admin_reviews_and_approves_a_one_page_pdf(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    llm = FakeLLM(
        {
            "parse_job": [PARSED],
            "fit_check": [FIT],
            "draft_resume": [DRAFT],
            "verify_claims": [{"bullets": [{"id": "b1", "supported": True}]}],
        }
    )
    owner, job = world["owner"], world["owner_job"]
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(owner))
    stream = events(response)
    run_id = stream[0][1]["run_id"]
    asked = [d for e, d, _ in stream if e == "awaiting_input"]
    assert asked[0]["data"]["kind"] == "review"
    assert stream[-1][1]["status"] == "awaiting_input"
    run = await run_row(db, run_id)
    assert run["billing"] == "owner" and run["llm_calls"] == 4
    (draft,) = await _execute(
        db, "SELECT * FROM resume_versions WHERE run_id = %s", uuid.UUID(run_id)
    )
    assert asked[0]["data"]["resume_version_id"] == str(draft["id"])
    assert draft["status"] == "draft" and draft["user_id"] == owner and draft["job_id"] == job
    bullets = draft["content"]["sections"][0]["items"][0]["bullets"]
    assert [(b["id"], b["change"]) for b in bullets] == [
        ("b1", "edited"),
        ("b2", "none"),
        ("b3", "none"),
    ]
    assert draft["verification"]["llm_checked"] == 1 and draft["critic"]["passed"] is True

    # A yes/no isn't an answer to the review.
    wrong = await post(
        make_app(FakeLLM()), f"/v1/runs/{run_id}/resume", {"decision": "yes"}, user_headers(owner)
    )
    assert wrong.status_code == 400 and "review" in wrong.json()["detail"]

    storage = MemoryStorage()
    why_me = {
        "line": "I built and shipped an API that real users rely on every day.",
        "cites": ["e1"],
    }
    app = make_app(FakeLLM({"why_me": [why_me]}))
    app.state.storage = storage
    review = {"decisions": {"b3": {"action": "remove"}}, "confirm_unproven": False}
    resumed = await post(app, f"/v1/runs/{run_id}/resume", {"review": review}, user_headers(owner))
    stream = events(resumed)
    assert stream[-1][1]["status"] == "completed"
    assert stream[-2][1]["message"] == READY
    (version,) = await _execute(db, "SELECT * FROM resume_versions WHERE id = %s", draft["id"])
    assert version["status"] == "approved" and version["approved_at"] is not None
    assert version["pages"] == 1 and len(version["share_token"]) == 22
    assert version["share_enabled"] is True
    kept = version["content"]["sections"][0]["items"][0]["bullets"]
    assert [b["id"] for b in kept] == ["b1", "b2"]
    key = f"{owner}/{draft['id']}/Test_Owner_Northwind_Labs_Backend_Engineer.pdf"
    assert version["pdf_path"] == key
    body, content_type = storage.objects[key]
    assert body.startswith(b"%PDF-") and content_type == "application/pdf"
    (user_job,) = await _execute(
        db, "SELECT status FROM user_jobs WHERE user_id = %s AND job_id = %s", owner, job
    )
    assert user_job["status"] == "prepared"
    assert (await run_row(db, run_id))["status"] == "completed"

    # The messages, with the share link (spec 3.8). The profile has no brief or links.
    drafts = await _execute(
        db,
        "SELECT * FROM outreach_drafts WHERE run_id = %s ORDER BY kind",
        uuid.UUID(run_id),
    )
    by_kind = {d["kind"]: d for d in drafts}
    assert sorted(by_kind) == ["cold_email", "connection_note", "referral_request"]
    link = f"http://localhost:8000/r/{version['share_token']}"
    note = by_kind["connection_note"]
    assert note["body"] == (
        "Hi there, I've applied for Northwind Labs's Backend Engineer role in Bengaluru. "
        "Would you consider my profile?"
    )
    assert note["char_count"] == len(note["body"]) and note["meta"]["char_limit"] == 200
    assert by_kind["referral_request"]["body"].endswith(f"Resume: {link}")
    email = by_kind["cold_email"]
    assert email["subject"] == "Backend Engineer application — Test Owner"
    assert why_me["line"] in email["body"] and link in email["body"]
    assert all(d["user_id"] == owner and d["job_id"] == job for d in drafts)
