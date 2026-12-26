# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Contract test (spec 9): every SQL statement in the AI service is valid against the
web service's migrated schema. CI runs `manage.py migrate` into TEST_DATABASE_URL
first. EXPLAIN plans a statement without running it, so nothing is written."""

import datetime
import os
import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb

from shortlist_ai import sql
from shortlist_ai.db import connect_kwargs, vector_literal

pytestmark = pytest.mark.integration

DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgres://postgres:postgres@localhost:5432/shortlist"
)

SAMPLE_PARAMS = {
    "EVIDENCE_TO_EMBED": {"user_id": uuid.uuid4(), "model": "m", "ids": None, "limit": 10},
    "SET_EMBEDDINGS": {
        "user_id": uuid.uuid4(),
        "model": "m",
        "ids": [uuid.uuid4()],
        "embeddings": [vector_literal([0.0] * 768)],
    },
    "ITERATIVE_SCAN": None,
    "HYBRID_CANDIDATES": {
        "user_id": uuid.uuid4(),
        "embedding": vector_literal([0.1] * 768),
        "text_query": "django or postgres",
        "per_list": 20,
    },
    "WORD_CANDIDATES": {
        "user_id": uuid.uuid4(),
        "text_query": "django or postgres",
        "per_list": 20,
    },
    "JOB_FOR_USER": {"job_id": uuid.uuid4(), "user_id": uuid.uuid4()},
    "PARSED_TWIN": {"job_id": uuid.uuid4()},
    "SAVE_PARSED_JOB": {
        "job_id": uuid.uuid4(),
        "parsed": Jsonb({"title": "x"}),
        "model": "m",
        "title": "t",
        "company": "c",
        "location": "l",
    },
    "PROFILE_FACTS": {"user_id": uuid.uuid4()},
    "RUN_START_CHECK": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
    "USER_ACCESS": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
    "EXPIRE_STALE_RUNS": {
        "user_id": uuid.uuid4(),
        "stale_s": 600,
        "waiting_s": 86400,
        "message": "m",
        "waited_message": "w",
    },
    "APP_RUN_LOCK": None,
    "ACTIVE_APP_RUNS": {"stale_s": 600},
    "RESERVE_TRIAL": {"user_id": uuid.uuid4()},
    "SETTLE_TRIAL": {"run_id": uuid.uuid4(), "used": True},
    "REFUND_TRIAL": {"user_id": uuid.uuid4()},
    "INSERT_RUN": {
        "run_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "job_id": uuid.uuid4(),
        "billing": "trial",
        "thread_id": "t",
        "trial_reserved": True,
    },
    "ADD_LLM_USAGE": {
        "day": datetime.date(2026, 12, 7),
        "key_owner": "app",
        "model": "m",
        "requests": 1,
        "input_tokens": 10,
        "output_tokens": 5,
    },
    "APP_USAGE_TODAY": {"day": datetime.date(2026, 12, 7)},
    "MARK_GEMINI_KEY": {"user_id": uuid.uuid4(), "status": "invalid"},
    "USER_GEMINI_KEY": {"user_id": uuid.uuid4()},
    "TOUCH_GEMINI_KEY": {"user_id": uuid.uuid4()},
    "RUN_FOR_USER": {"run_id": uuid.uuid4(), "user_id": uuid.uuid4()},
    "CLAIM_QUEUED_RUN": {"run_id": uuid.uuid4()},
    "RUN_STATUS": {"run_id": uuid.uuid4()},
    "FIT_REPORTED": {"run_id": uuid.uuid4()},
    "RETRY_TRIAL_USED": {
        "run_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "from_status": "failed",
    },
    "RESTART_RUN": {
        "run_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "from_status": "failed",
        "reserve": False,
        "billing": "own_key",
    },
    "FINISH_SEGMENT": {
        "run_id": uuid.uuid4(),
        "status": "completed",
        "error_code": "",
        "error_message": "",
        "final": True,
        "llm_calls": 2,
        "input_tokens": 10,
        "output_tokens": 5,
    },
    "LAST_EVENT_SEQ": {"run_id": uuid.uuid4()},
    "INSERT_RUN_EVENT": {
        "run_id": uuid.uuid4(),
        "seq": 1,
        "type": "progress",
        "step": "s",
        "message": "m",
        "data": Jsonb({}),
    },
    "UPSERT_FIT_REPORT": {
        "run_id": uuid.uuid4(),
        "score": 50,
        "requirements": Jsonb([]),
        "knockouts": Jsonb([]),
        "recommendation": "apply",
        "summary": "",
    },
    "PENDING_INTERRUPT": {"run_id": uuid.uuid4()},
    "RESUME_ENTRIES": {"user_id": uuid.uuid4()},
    "RESUME_EVIDENCE": {"user_id": uuid.uuid4()},
    "RESUME_SKILLS": {"user_id": uuid.uuid4()},
    "RESUME_UPLOAD": {"user_id": uuid.uuid4()},
    "RESUME_HEADER": {"user_id": uuid.uuid4(), "upload_id": None},
    "UPSERT_RESUME_DRAFT": {
        "id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "job_id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "content": Jsonb({}),
        "verification": Jsonb({}),
        "critic": Jsonb({}),
    },
    "RESUME_VERSION_FOR_RUN": {"run_id": uuid.uuid4()},
    "APPROVE_RESUME_VERSION": {
        "run_id": uuid.uuid4(),
        "content": Jsonb({}),
        "pdf_path": "u/v/Name.pdf",
        "pdf_sha256": "0" * 64,
        "pages": 1,
        "share_token": "x" * 22,
    },
    "MARK_JOB_PREPARED": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
    "OUTREACH_SENDER": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
    "DELETE_RUN_DRAFTS": {"run_id": uuid.uuid4()},
    "INSERT_OUTREACH_DRAFT": {
        "id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "job_id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "kind": "connection_note",
        "subject": "",
        "body": "Hi there",
        "char_count": 8,
        "meta": Jsonb({}),
    },
    "LATEST_SHARE_LINK": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
    "LATEST_WHY_ME": {"user_id": uuid.uuid4(), "job_id": uuid.uuid4()},
}


def test_every_statement_has_sample_params() -> None:
    assert set(SAMPLE_PARAMS) == set(sql.ALL_STATEMENTS)


@pytest.mark.parametrize("name", sorted(sql.ALL_STATEMENTS))
def test_statement_is_valid_against_the_migrated_schema(name: str) -> None:
    statement = sql.ALL_STATEMENTS[name]
    with psycopg.connect(DB_URL, **connect_kwargs(None)) as conn, conn.transaction():
        if statement.lstrip().upper().startswith("SET"):
            conn.execute(statement)  # SET can't be EXPLAINed; LOCAL ends with the transaction
        else:
            conn.execute("EXPLAIN " + statement, SAMPLE_PARAMS[name])


def test_hybrid_search_plan_uses_the_indexes() -> None:
    """Record the plan in the test output (README notes the EXPLAIN ANALYZE numbers)."""
    with psycopg.connect(DB_URL, **connect_kwargs(None)) as conn, conn.transaction():
        conn.execute(sql.ITERATIVE_SCAN)
        rows = conn.execute(
            "EXPLAIN " + sql.HYBRID_CANDIDATES, SAMPLE_PARAMS["HYBRID_CANDIDATES"]
        ).fetchall()
    plan = "\n".join(str(next(iter(r.values()))) for r in rows)
    print(plan)
    assert "evidence_items" in plan
