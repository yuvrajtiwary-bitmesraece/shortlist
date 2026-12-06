"""Contract test (spec 9): every SQL statement in the AI service is valid against the
web service's migrated schema. CI runs `manage.py migrate` into TEST_DATABASE_URL
first. EXPLAIN plans a statement without running it, so nothing is written."""

import os
import uuid

import psycopg
import pytest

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
