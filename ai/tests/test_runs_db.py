# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Runs end to end against a real Postgres with web's schema and LangGraph's checkpoint
tables (spec 9): parse once, stream a run, pause at the knockout gate, resume from a
fresh app (a new process as far as the run can tell), retry a failure from its
checkpoint, one active run per user, no access to other users' jobs or runs, and an
admin's run through the resume review to an approved one-page PDF and its messages.

Trials (spec 3.12): exactly 2 runs per new account, reserved at the start, consumed at
the review screen, refunded on failure, a stop before the fit report or a stuck run;
the daily budget; the concurrency cap; and runs on the user's own Gemini key.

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
import structlog
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import BaseModel

from shortlist_ai import quota
from shortlist_ai.app import create_app
from shortlist_ai.db import Database
from shortlist_ai.embed.embedder import FakeEmbedder
from shortlist_ai.embed.store import embed_pending
from shortlist_ai.graphs.application.graph import READY
from shortlist_ai.llm import FakeLLM, Generation, LLMError, LLMKeyInvalid, Task
from shortlist_ai.resumes import store as resume_store
from shortlist_ai.runs import store as run_store
from shortlist_ai.settings import Settings
from shortlist_ai.setup_db import setup

from .conftest import SECRET, bearer, make_token, service_headers
from .qstash_sign import AI_BASE
from .qstash_sign import SETTINGS as QSTASH
from .qstash_sign import signature as qstash_signature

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
NO_LINES = "Your profile has no job or project lines to build a resume from."
FERNET_KEY = Fernet.generate_key().decode()
# The draft rewords e2, the second line of the resume, so it is b2 (bullets keep
# the resume's order).
VERIFIED = {"bullets": [{"id": "b2", "supported": True}]}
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
               college_name, degree, field, grad_year,
               years_experience, skills, github_username, brief_line, linkedin_premium,
               templates, followup_days, auto_prepare, auto_prepare_min_score, trial_runs_left,
               onboarding_state, is_demo, created_at, updated_at)
           VALUES (%s, '', '', '', 'Bengaluru', '{}', '', 'B.Tech', '', NULL, %s,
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
    await embed_pending(db, FakeEmbedder(), user_id)


async def _insert_job(db: Database, owner: uuid.UUID, sha: str = "") -> uuid.UUID:
    job_id = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO jobs (id, source, owner_id, title, company, company_domain,
               location_raw, url, description, description_sha256, parsed_model, created_at)
           VALUES (%s, 'paste', %s, '', '', '', '', '', %s, %s, '', now())""",
        job_id,
        owner,
        "Backend Engineer at Northwind Labs. Must have Django and PostgreSQL.",
        sha or uuid.uuid4().hex * 2,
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
        """INSERT INTO profile_entries (id, user_id, kind, section, org, title, field, location,
               start_date, end_date, score, tech, url, links, sort_order, archived_at, created_at)
           VALUES (%s, %s, 'experience', '', 'Test Logistics', 'Backend Intern', '', 'Pune',
               'Jan 2025', 'Jun 2025', '', '{}', '', '{}', 0, NULL, now())""",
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
    await embed_pending(db, FakeEmbedder(), user_id)


@pytest.fixture
async def world(db: Database) -> AsyncIterator[dict[str, uuid.UUID]]:
    alice, bob = await _insert_user(db), await _insert_user(db)
    owner = await _insert_user(db, staff=True)  # in ADMIN_EMAILS: billing "owner"
    carol = await _insert_user(db)  # a trial user whose profile has resume lines
    await _insert_evidence(db, alice)  # evidence but no lines: runs stop at the draft
    await _insert_entry(db, owner)
    await _insert_entry(db, carol)
    job = await _insert_job(db, alice)
    owner_job = await _insert_job(db, owner)
    carol_job = await _insert_job(db, carol)
    yield {
        "alice": alice,
        "bob": bob,
        "job": job,
        "owner": owner,
        "owner_job": owner_job,
        "carol": carol,
        "carol_job": carol_job,
    }
    users = [alice, bob, owner, carol]
    await _execute(
        db, "DELETE FROM llm_usage_daily WHERE key_owner = ANY(%s)", [str(u) for u in users]
    )
    await _execute(db, "DELETE FROM api_credentials WHERE user_id = ANY(%s)", users)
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


async def trials_left(db: Database, user_id: uuid.UUID) -> int:
    (row,) = await _execute(db, "SELECT trial_runs_left FROM profiles WHERE user_id = %s", user_id)
    return int(row["trial_runs_left"])


async def app_requests(db: Database) -> int:
    rows = await _execute(
        db,
        "SELECT coalesce(sum(requests), 0) AS n FROM llm_usage_daily "
        "WHERE key_owner = 'app' AND pacific_date = %s",
        quota.pacific_today(datetime.now(UTC)),
    )
    return int(rows[0]["n"])


async def save_key(db: Database, user_id: uuid.UUID, status: str = "ok") -> None:
    token = Fernet(FERNET_KEY.encode()).encrypt(b"AIzaTestKeyForShortlist1234").decode()
    await _execute(
        db,
        """INSERT INTO api_credentials (id, user_id, provider, ciphertext, last4, status,
               created_at)
           VALUES (%s, %s, 'gemini', %s, '1234', %s, now())""",
        uuid.uuid4(),
        user_id,
        token,
        status,
    )


def to_review() -> FakeLLM:
    """One run from the start to the review screen (4 calls)."""
    return FakeLLM(
        {
            "parse_job": [PARSED],
            "fit_check": [FIT],
            "draft_resume": [DRAFT],
            "verify_claims": [VERIFIED],
        }
    )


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


async def test_the_same_post_pasted_by_two_people_is_parsed_once(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    sha = uuid.uuid4().hex * 2
    alices = await _insert_job(db, world["alice"], sha)
    bobs = await _insert_job(db, world["bob"], sha)
    llm = FakeLLM({"parse_job": [PARSED]})
    body = {"job_id": str(alices), "user_id": str(world["alice"])}
    first = await post(make_app(llm), "/v1/jobs/parse", body, service_headers())
    assert first.json()["cached"] is False
    body = {"job_id": str(bobs), "user_id": str(world["bob"])}
    second = await post(make_app(llm), "/v1/jobs/parse", body, service_headers())
    assert second.status_code == 200, second.text
    data = second.json()
    assert data["cached"] is True and data["parsed"]["title"] == "Backend Engineer"
    assert len(llm.calls) == 1
    (job,) = await _execute(db, "SELECT title, parsed FROM jobs WHERE id = %s", bobs)
    assert job["title"] == "Backend Engineer" and job["parsed"] is not None  # saved on Bob's row


async def test_parse_endpoint_hides_other_users_jobs(world: dict[str, uuid.UUID]) -> None:
    body = {"job_id": str(world["job"]), "user_id": str(world["bob"])}
    response = await post(make_app(FakeLLM()), "/v1/jobs/parse", body, service_headers())
    assert response.status_code == 404


async def test_a_run_streams_progress_and_stores_the_fit_report(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    used_before = await app_requests(db)
    response = await post(
        make_app(llm), "/v1/runs", {"job_id": str(world["job"])}, user_headers(world["alice"])
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    stream = events(response)
    assert stream[0][0] == "run"
    run_id = stream[0][1]["run_id"]
    # Alice has evidence but no resume lines: the fit check works, the draft can't.
    assert stream[-1] == ("end", {"status": "failed", "message": NO_LINES}, None)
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
    assert row["status"] == "failed" and row["finished_at"] is not None
    assert row["billing"] == "trial" and row["llm_calls"] == 2
    # The fit report came out before the failure on her own data: the trial is used.
    assert row["trial_reserved"] is False and await trials_left(db, world["alice"]) == 1
    assert await app_requests(db) >= used_before + 2  # counted on Shortlist's key
    (report,) = await _execute(db, "SELECT * FROM fit_reports WHERE run_id = %s", uuid.UUID(run_id))
    assert report["score"] == 60 and report["recommendation"] == "apply"
    cited = report["requirements"][0]["evidence_ids"]
    owned = await _execute(
        db, "SELECT count(*) AS n FROM evidence_items WHERE user_id = %s AND id::text = ANY(%s)",
        world["alice"], cited,
    )  # fmt: skip
    assert cited and owned[0]["n"] == len(cited)  # cites only Alice's own evidence


@pytest.mark.parametrize(("answer", "status"), [("no", "cancelled"), ("yes", "failed")])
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
    waiting = await run_row(db, run_id)
    assert waiting["status"] == "awaiting_input" and waiting["trial_reserved"] is True
    assert await trials_left(db, world["alice"]) == 1  # held while the question waits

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
    # "No" stops the run; "yes" goes on to the draft, which fails (no resume lines).
    # Either way the fit report is out, so the trial is used (security audit, 2026-12-09).
    assert row["trial_reserved"] is False and await trials_left(db, world["alice"]) == 1
    (report,) = await _execute(
        db, "SELECT score FROM fit_reports WHERE run_id = %s", uuid.UUID(run_id)
    )
    assert report["score"] <= 40  # the fit report stays, capped by the deal-breaker


async def _insert_run(
    db: Database,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    status: str,
    *,
    billing: str = "trial",
    reserved: bool = False,
) -> uuid.UUID:
    run_id = uuid.uuid4()
    await _execute(
        db,
        """INSERT INTO runs (id, user_id, job_id, kind, billing, status, thread_id,
               trial_reserved, llm_calls, input_tokens, output_tokens, error_code,
               error_message, started_at, created_at)
           VALUES (%s, %s, %s, 'application', %s, %s, %s, %s, 0, 0, 0, '', '', now(), now())""",
        run_id,
        user_id,
        job_id,
        billing,
        status,
        str(run_id),
        reserved,
    )
    if reserved:
        await _execute(
            db,
            "UPDATE profiles SET trial_runs_left = trial_runs_left - 1 WHERE user_id = %s",
            user_id,
        )
    return run_id


async def test_one_active_run_per_user_and_stale_runs_expire(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    alice, job = world["alice"], world["job"]
    stuck = await _insert_run(db, alice, job, "running", reserved=True)
    unanswered = await _insert_run(db, alice, job, "awaiting_input", reserved=True)
    assert await trials_left(db, alice) == 0
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    busy = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(alice))
    assert busy.status_code == 403  # both trials are held
    assert busy.json()["detail"] == quota.no_trials(2)

    await _execute(db, "UPDATE profiles SET trial_runs_left = 1 WHERE user_id = %s", alice)
    busy = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(alice))
    assert busy.status_code == 409
    assert "already have a run going" in busy.json()["detail"]
    assert await trials_left(db, alice) == 1  # the refused insert gave its trial back

    await _execute(
        db, "UPDATE runs SET started_at = now() - interval '20 minutes' WHERE id = %s", stuck
    )
    await _execute(
        db, "UPDATE runs SET started_at = now() - interval '2 days' WHERE id = %s", unanswered
    )
    fresh = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(alice))
    assert fresh.status_code == 200
    expired = await run_row(db, str(stuck))
    assert expired["status"] == "failed" and expired["error_code"] == "stale"
    waited = await run_row(db, str(unanswered))
    assert waited["status"] == "cancelled" and waited["error_code"] == "unanswered"
    assert not expired["trial_reserved"] and not waited["trial_reserved"]
    # 1 + 2 refunds, then the new run used one: its fit report came out before it
    # failed on Alice's missing resume lines (security audit, 2026-12-09).
    assert await trials_left(db, alice) == 2


async def test_an_unanswered_deal_breaker_after_the_fit_report_uses_the_trial(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    alice, job = world["alice"], world["job"]
    unanswered = await _insert_run(db, alice, job, "awaiting_input", reserved=True)
    await _execute(
        db,
        """INSERT INTO fit_reports (run_id, score, requirements, knockouts, recommendation,
               summary)
           VALUES (%s, 30, '[]', '[]', 'skip', '')""",
        unanswered,
    )
    await _execute(
        db, "UPDATE runs SET started_at = now() - interval '2 days' WHERE id = %s", unanswered
    )
    assert await trials_left(db, alice) == 1
    await run_store.expire_stale(
        db, alice, 600, "stuck", waiting_s=86_400, waited_message="unanswered"
    )
    waited = await run_row(db, str(unanswered))
    assert waited["status"] == "cancelled" and not waited["trial_reserved"]
    assert await trials_left(db, alice) == 1  # used, not given back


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
    carol, job = world["carol"], world["carol_job"]
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [LLMError()]})
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    stream = events(response)
    run_id = stream[0][1]["run_id"]
    assert stream[-1][1] == {"status": "failed", "message": LLMError.message}
    row = await run_row(db, run_id)
    assert row["status"] == "failed" and row["error_message"] == LLMError.message
    assert await trials_left(db, carol) == 2  # the failure refunded the trial

    retry_llm = FakeLLM({"fit_check": [FIT], "draft_resume": [DRAFT], "verify_claims": [VERIFIED]})
    retried = await post(make_app(retry_llm), f"/v1/runs/{run_id}/resume", {}, user_headers(carol))
    assert events(retried)[-1][1]["status"] == "awaiting_input"  # the review screen
    tasks = [task for task, _, _ in retry_llm.calls]
    assert tasks == ["fit_check", "draft_resume", "verify_claims"]  # parsing wasn't redone
    finished = await run_row(db, run_id)
    assert finished["status"] == "awaiting_input" and finished["error_message"] == ""
    # The retry reserved a trial again, and reaching the review consumed it.
    assert finished["trial_reserved"] is False and await trials_left(db, carol) == 1
    assert finished["trial_used"] is True
    finished_events = await _execute(
        db, "SELECT type FROM run_events WHERE run_id = %s ORDER BY seq", uuid.UUID(run_id)
    )
    assert "error" in [e["type"] for e in finished_events]  # the timeline keeps the failure


class _ContextSeeingLLM(FakeLLM):
    """Notes the log context each model call runs in."""

    def __init__(self, script: dict[Task, list[Any]]) -> None:
        super().__init__(script)
        self.contexts: list[dict[str, Any]] = []

    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        self.contexts.append(structlog.contextvars.get_contextvars())
        return await super().structured(
            task, schema, system, user, max_output_tokens=max_output_tokens
        )


async def test_every_log_line_of_a_run_carries_its_id(
    db: Database, world: dict[str, uuid.UUID], caplog: pytest.LogCaptureFixture
) -> None:
    carol, job = world["carol"], world["carol_job"]
    llm = _ContextSeeingLLM({"parse_job": [PARSED], "fit_check": [RuntimeError("boom")]})
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    stream = events(response)
    run_id = stream[0][1]["run_id"]
    assert stream[-1][1]["status"] == "failed"
    assert [c.get("run_id") for c in llm.contexts] == [run_id, run_id]
    assert "run segment failed" in [r.getMessage() for r in caplog.records]
    assert "run_id" not in structlog.contextvars.get_contextvars()  # nothing left behind


async def test_retrying_a_run_whose_free_run_was_used_takes_no_other(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    """One free run pays for one run, however many tries it takes (2026-12-13)."""
    alice, job = world["alice"], world["job"]
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [FIT]})
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(alice))
    run_id = events(response)[0][1]["run_id"]
    # The fit report came out, then the draft failed on her missing resume lines.
    failed = await run_row(db, run_id)
    assert failed["error_code"] == "run" and failed["trial_used"] is True
    assert await trials_left(db, alice) == 1
    await _execute(db, "UPDATE profiles SET trial_runs_left = 0 WHERE user_id = %s", alice)
    await _insert_entry(db, alice)  # she adds her lines and tries again

    # Google fails this try: no free run is taken, so none is given back either.
    google_down = FakeLLM({"draft_resume": [LLMError()]})
    again = await post(make_app(google_down), f"/v1/runs/{run_id}/resume", {}, user_headers(alice))
    assert events(again)[-1][1] == {"status": "failed", "message": LLMError.message}
    assert await trials_left(db, alice) == 0
    assert (await run_row(db, run_id))["trial_used"] is True

    works = FakeLLM({"draft_resume": [DRAFT], "verify_claims": [VERIFIED]})
    retried = await post(make_app(works), f"/v1/runs/{run_id}/resume", {}, user_headers(alice))
    assert events(retried)[-1][1]["status"] == "awaiting_input"  # the review screen
    assert [task for task, _, _ in works.calls] == ["draft_resume", "verify_claims"]
    reviewed = await run_row(db, run_id)
    assert reviewed["status"] == "awaiting_input" and reviewed["trial_reserved"] is False
    assert await trials_left(db, alice) == 0  # still none taken


async def test_retrying_a_run_whose_free_run_went_back_needs_one(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [LLMError()]})
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    run_id = events(response)[0][1]["run_id"]
    assert (await run_row(db, run_id))["trial_used"] is False  # Google failed: given back
    await _execute(db, "UPDATE profiles SET trial_runs_left = 0 WHERE user_id = %s", carol)
    retry = await post(make_app(FakeLLM()), f"/v1/runs/{run_id}/resume", {}, user_headers(carol))
    assert retry.status_code == 403
    assert (await run_row(db, run_id))["status"] == "failed"


async def test_retrying_a_failed_free_run_uses_a_key_saved_since(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    """The failure asked for the user's own key; "Try again" must then use it."""
    carol, job = world["carol"], world["carol_job"]
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [LLMError()]})
    response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    run_id = events(response)[0][1]["run_id"]
    await _execute(db, "UPDATE profiles SET trial_runs_left = 0 WHERE user_id = %s", carol)
    await save_key(db, carol)
    before = await app_requests(db)

    works = FakeLLM({"fit_check": [FIT], "draft_resume": [DRAFT], "verify_claims": [VERIFIED]})
    app = make_app(works, field_encryption_keys=FERNET_KEY)
    retry = await post(app, f"/v1/runs/{run_id}/resume", {}, user_headers(carol))
    assert events(retry)[-1][1]["status"] == "awaiting_input"
    row = await run_row(db, run_id)
    assert row["billing"] == "own_key"
    assert row["trial_used"] is False and row["trial_reserved"] is False
    assert await trials_left(db, carol) == 0
    assert await app_requests(db) == before


async def test_a_paused_run_keeps_the_links_of_the_resume_it_came_from(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    """Each upload numbers its hidden links from [URL_1], so a resume confirmed while a
    run waits for its review must not lend the run its links."""
    owner = world["owner"]

    async def confirm(url: str) -> None:
        await _execute(
            db,
            """INSERT INTO resume_uploads (id, user_id, sha256, page_count, url_map,
                   confirmed_at, created_at)
               VALUES (%s, %s, %s, 1, %s, clock_timestamp(), now())""",
            uuid.uuid4(),
            owner,
            uuid.uuid4().hex * 2,
            json.dumps({"[URL_1]": url}),
        )

    try:
        assert (await resume_store.material(db, owner))["upload_id"] is None
        assert (await resume_store.header(db, owner, None)).url_map == {}
        await confirm("https://github.com/asha/ledger")
        drafted_from = (await resume_store.material(db, owner))["upload_id"]
        await confirm("https://github.com/asha/chat-app")
        for upload, repo in (
            (drafted_from, "ledger"),
            (None, "chat-app"),  # a run from before the id was kept
            (str(uuid.uuid4()), "chat-app"),  # an upload deleted since
        ):
            found = await resume_store.header(db, owner, upload)
            assert found.url_map == {"[URL_1]": f"https://github.com/asha/{repo}"}
    finally:
        await _execute(db, "DELETE FROM resume_uploads WHERE user_id = %s", owner)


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
            "verify_claims": [VERIFIED],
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
        ("b1", "none"),
        ("b2", "edited"),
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


async def test_a_new_account_gets_exactly_two_runs(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    llm = FakeLLM(
        {
            "parse_job": [PARSED],
            "fit_check": [FIT, FIT],
            "draft_resume": [DRAFT, DRAFT],
            "verify_claims": [VERIFIED, VERIFIED],
        }
    )
    for left in (1, 0):
        response = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
        assert events(response)[-1][1]["status"] == "awaiting_input"
        assert await trials_left(db, carol) == left
    third = await post(make_app(llm), "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    assert third.status_code == 403
    assert third.json()["detail"] == quota.no_trials(2)
    assert "Add your free Gemini key" in third.json()["detail"]


async def test_own_key_runs_use_no_trial_and_are_counted_under_the_user(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    await _execute(db, "UPDATE profiles SET trial_runs_left = 0 WHERE user_id = %s", carol)
    await save_key(db, carol)
    app = make_app(to_review(), field_encryption_keys=FERNET_KEY)
    response = await post(app, "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    assert response.status_code == 200, response.text
    run = await run_row(db, events(response)[0][1]["run_id"])
    assert run["billing"] == "own_key" and run["status"] == "awaiting_input"
    assert run["trial_reserved"] is False and await trials_left(db, carol) == 0
    (usage,) = await _execute(
        db,
        "SELECT sum(requests) AS n FROM llm_usage_daily WHERE key_owner = %s AND model = 'fake'",
        str(carol),
    )
    assert usage["n"] == 4
    (key,) = await _execute(
        db, "SELECT last_used_at FROM api_credentials WHERE user_id = %s", carol
    )
    assert key["last_used_at"] is not None


async def test_a_key_google_refuses_is_marked_and_asked_for_again(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    await save_key(db, carol)
    llm = FakeLLM({"parse_job": [PARSED], "fit_check": [LLMKeyInvalid()]})
    app = make_app(llm, field_encryption_keys=FERNET_KEY)
    response = await post(app, "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    assert events(response)[-1][1] == {"status": "failed", "message": quota.KEY_INVALID}
    (key,) = await _execute(db, "SELECT status FROM api_credentials WHERE user_id = %s", carol)
    assert key["status"] == "invalid"
    assert await trials_left(db, carol) == 2  # no trial was touched

    # The next start stops before any run: no quiet switch to Shortlist's key.
    again = await post(
        make_app(to_review(), field_encryption_keys=FERNET_KEY),
        "/v1/runs",
        {"job_id": str(job)},
        user_headers(carol),
    )
    assert again.status_code == 403 and again.json()["detail"] == quota.KEY_INVALID


async def test_when_todays_budget_is_used_up_trial_runs_wait(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    # Fewer calls left than one run needs (10): blocked, with the reset time in IST.
    app = make_app(to_review(), app_daily_llm_budget=5)
    blocked = await post(app, "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    assert blocked.status_code == 429
    detail = blocked.json()["detail"]
    assert detail.startswith("Today's free runs are used up. Add your free Gemini key")
    assert " IST" in detail
    assert await trials_left(db, carol) == 2

    # Admins are inside the same budget; own-key users aren't.
    owner = await post(
        make_app(to_review(), app_daily_llm_budget=5),
        "/v1/runs",
        {"job_id": str(world["owner_job"])},
        user_headers(world["owner"]),
    )
    assert owner.status_code == 429
    await save_key(db, carol)
    own = await post(
        make_app(to_review(), app_daily_llm_budget=5, field_encryption_keys=FERNET_KEY),
        "/v1/runs",
        {"job_id": str(job)},
        user_headers(carol),
    )
    assert own.status_code == 200


async def test_at_most_n_app_key_runs_at_once(db: Database, world: dict[str, uuid.UUID]) -> None:
    carol, job = world["carol"], world["carol_job"]
    await _insert_run(db, world["bob"], world["job"], "running", billing="owner")
    app = make_app(to_review(), app_max_concurrent_runs=1)
    busy = await post(app, "/v1/runs", {"job_id": str(job)}, user_headers(carol))
    assert busy.status_code == 429 and busy.json()["detail"] == quota.BUSY
    assert await trials_left(db, carol) == 2  # nothing reserved

    await save_key(db, carol)  # own-key runs don't share Shortlist's key, so no cap
    own = await post(
        make_app(to_review(), app_max_concurrent_runs=1, field_encryption_keys=FERNET_KEY),
        "/v1/runs",
        {"job_id": str(job)},
        user_headers(carol),
    )
    assert own.status_code == 200


# --- Background runs (EarlyBird auto-prepare, Block 10) ---


async def deliver(app: FastAPI, run_id: uuid.UUID, *, sign: bool = True) -> httpx.Response:
    """What QStash sends: the run id, signed for this exact URL."""
    path = f"/internal/runs/{run_id}/execute"
    body = json.dumps({"run_id": str(run_id)}).encode()
    headers = {"Content-Type": "application/json"}
    if sign:
        headers["Upstash-Signature"] = qstash_signature(AI_BASE + path, body)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url=AI_BASE) as client:
            return await client.post(path, content=body, headers=headers, timeout=60)
    finally:
        if app.state.db is not None:
            await app.state.db.close()


async def queued(db: Database, user_id: uuid.UUID, job_id: uuid.UUID, billing: str) -> uuid.UUID:
    run_id = await _insert_run(db, user_id, job_id, "queued", billing=billing)
    await _execute(db, "UPDATE runs SET started_at = NULL WHERE id = %s", run_id)
    return run_id


async def test_a_background_run_stops_at_the_review_screen_once(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    await save_key(db, carol)
    run_id = await queued(db, carol, job, "own_key")
    app = make_app(to_review(), field_encryption_keys=FERNET_KEY, **QSTASH)
    response = await deliver(app, run_id)
    assert response.status_code == 200 and response.json() == {"status": "awaiting_input"}
    run = await run_row(db, str(run_id))
    assert run["status"] == "awaiting_input" and run["llm_calls"] == 4
    assert run["trial_reserved"] is False and await trials_left(db, carol) == 2
    kinds = await _execute(db, "SELECT type FROM run_events WHERE run_id = %s", run_id)
    assert "awaiting_input" in {k["type"] for k in kinds}  # the timeline shows it later

    # QStash delivers the same message again: nothing runs twice.
    again = await deliver(make_app(FakeLLM(), field_encryption_keys=FERNET_KEY, **QSTASH), run_id)
    assert again.json() == {"status": "awaiting_input"}
    assert (await run_row(db, str(run_id)))["llm_calls"] == 4


async def test_a_background_run_needs_a_signature(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol, job = world["carol"], world["carol_job"]
    run_id = await queued(db, carol, job, "own_key")
    response = await deliver(make_app(FakeLLM(), **QSTASH), run_id, sign=False)
    assert response.status_code == 401
    assert (await run_row(db, str(run_id)))["status"] == "queued"


@pytest.mark.parametrize(
    ("billing", "with_key", "message"),
    [
        ("own_key", False, quota.KEY_INVALID),  # the key was removed since
        ("trial", True, None),  # never spends a free run without a click
    ],
)
async def test_a_background_run_needs_the_users_own_key(
    db: Database, world: dict[str, uuid.UUID], billing: str, with_key: bool, message: str | None
) -> None:
    from shortlist_ai.runs.runner import BACKGROUND_NEEDS_KEY

    carol, job = world["carol"], world["carol_job"]
    if with_key:
        await save_key(db, carol)
    run_id = await queued(db, carol, job, billing)
    app = make_app(to_review(), field_encryption_keys=FERNET_KEY, **QSTASH)
    response = await deliver(app, run_id)
    assert response.status_code == 200 and response.json() == {"status": "failed"}
    run = await run_row(db, str(run_id))
    assert run["status"] == "failed" and run["llm_calls"] == 0
    assert run["error_message"] == (message or BACKGROUND_NEEDS_KEY)
    assert await trials_left(db, carol) == 2


# --- Reading a resume and embedding evidence on the user's own key (delta 2026-12-08) ---


async def usage_for(db: Database, owner: str) -> int:
    (row,) = await _execute(
        db,
        "SELECT coalesce(sum(requests), 0) AS n FROM llm_usage_daily WHERE key_owner = %s",
        owner,
    )
    return int(row["n"])


async def test_a_resume_is_read_on_the_users_own_key(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    from .test_profile_extract import MASKED, REPLY

    carol = world["carol"]
    await save_key(db, carol)
    app = make_app(FakeLLM({"extract_profile": [REPLY]}), field_encryption_keys=FERNET_KEY)
    body = {"text": MASKED, "user_id": str(carol)}
    response = await post(app, "/v1/profile/extract", body, service_headers())
    assert response.status_code == 200, response.text
    assert await usage_for(db, str(carol)) == 1


async def test_a_refused_key_is_marked_and_shortlists_key_reads_the_resume(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    from .test_profile_extract import MASKED, REPLY

    carol = world["carol"]
    await save_key(db, carol)
    llm = FakeLLM({"extract_profile": [LLMKeyInvalid(), REPLY]})
    app = make_app(llm, field_encryption_keys=FERNET_KEY)
    body = {"text": MASKED, "user_id": str(carol)}
    response = await post(app, "/v1/profile/extract", body, service_headers())
    assert response.status_code == 200, response.text
    (key,) = await _execute(db, "SELECT status FROM api_credentials WHERE user_id = %s", carol)
    assert key["status"] == "invalid"
    assert await usage_for(db, str(carol)) == 0  # the failed call isn't counted


async def test_evidence_is_embedded_on_the_users_own_key(
    db: Database, world: dict[str, uuid.UUID]
) -> None:
    carol = world["carol"]
    await save_key(db, carol)
    await _insert_evidence(db, carol)
    # Left to embed, as after a resume is confirmed.
    await _execute(db, "UPDATE evidence_items SET embedding = NULL WHERE user_id = %s", carol)
    app = make_app(to_review(), field_encryption_keys=FERNET_KEY)
    response = await post(app, "/v1/embed", {"user_id": str(carol)}, service_headers())
    assert response.status_code == 200, response.text
    assert response.json()["embedded"] > 0
    assert await usage_for(db, str(carol)) >= 1
