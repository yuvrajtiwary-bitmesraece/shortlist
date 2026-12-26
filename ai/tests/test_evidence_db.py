# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evidence storage and hybrid search against a real Postgres with web's schema.

CI migrates the web service's schema into TEST_DATABASE_URL first (see ci.yml). Rows
are committed (search uses its own pooled connections) and deleted afterwards.
"""

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shortlist_ai.db import Database
from shortlist_ai.embed.embedder import FakeEmbedder, Kind
from shortlist_ai.embed.search import search
from shortlist_ai.embed.store import embed_pending
from shortlist_ai.llm import LLMRateLimited

from .conftest import service_headers

pytestmark = pytest.mark.integration

DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgres://postgres:postgres@localhost:5432/shortlist"
)

BULLETS = [
    "Built an order-tracking API in Django REST Framework serving 2,000 daily users",
    "Reduced nightly ETL runtime by 35% by batching upsert queries in PostgreSQL",
    "Shipped a habit tracker PWA in React with offline sync",
    "Led a team of 4 in a 36-hour hackathon building a Flutter app",
    "Wrote Terraform modules for AWS ECS deployments",
]


@pytest.fixture
async def db() -> AsyncIterator[Database]:
    database = Database(DB_URL, sslmode=None)
    yield database
    await database.close()


async def _insert_user(db: Database) -> uuid.UUID:
    user_id = uuid.uuid4()
    async with db.connection() as conn:
        await conn.execute(
            """INSERT INTO accounts_user (id, password, is_superuser, first_name, last_name,
                   email, is_staff, is_active, date_joined)
               VALUES (%s, '', false, '', '', %s, false, true, now())""",
            (user_id, f"{user_id}@example.com"),
        )
    return user_id


async def _insert_evidence(
    db: Database, user_id: uuid.UUID, texts: list[str], archived: bool = False
) -> list[uuid.UUID]:
    ids = [uuid.uuid4() for _ in texts]
    async with db.connection() as conn:
        for i, (evidence_id, text) in enumerate(zip(ids, texts, strict=True)):
            await conn.execute(
                """INSERT INTO evidence_items (id, user_id, source, source_ref, text, url,
                       embedding_model, archived_at, created_at)
                   VALUES (%s, %s, 'resume_bullet', %s, %s, '', '', %s, %s)""",
                (
                    evidence_id,
                    user_id,
                    f"Experience › Test › bullet {i + 1}",
                    text,
                    datetime.now(UTC) if archived else None,
                    datetime.now(UTC),
                ),
            )
    return ids


@pytest.fixture
async def users(db: Database) -> AsyncIterator[list[uuid.UUID]]:
    created = [await _insert_user(db), await _insert_user(db)]
    yield created
    async with db.connection() as conn:
        await conn.execute("DELETE FROM evidence_items WHERE user_id = ANY(%s)", (created,))
        await conn.execute("DELETE FROM accounts_user WHERE id = ANY(%s)", (created,))


async def test_embed_pending_stores_vectors_once(db: Database, users: list[uuid.UUID]) -> None:
    alice, _ = users
    await _insert_evidence(db, alice, BULLETS)
    embedder = FakeEmbedder()
    assert await embed_pending(db, embedder, alice) == len(BULLETS)
    assert await embed_pending(db, embedder, alice) == 0  # nothing left to do
    async with db.connection() as conn:
        cursor = await conn.execute(
            "SELECT count(*) AS n FROM evidence_items "
            "WHERE user_id = %s AND embedding IS NOT NULL AND embedding_model = %s",
            (alice, embedder.model),
        )
        assert (await cursor.fetchone())["n"] == len(BULLETS)  # type: ignore[index]
    # One embedding request for the whole batch, with the document prefix.
    assert len(embedder.calls) == 1 and embedder.calls[0][1] == "document"


async def test_no_connection_is_held_while_google_answers(
    db: Database, users: list[uuid.UUID]
) -> None:
    alice, _ = users
    await _insert_evidence(db, alice, BULLETS[:2])
    pool = await db.pool()
    in_use: list[int] = []

    class Watching(FakeEmbedder):
        async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
            stats = pool.get_stats()
            in_use.append(stats["pool_size"] - stats["pool_available"])
            return await super().embed(texts, kind)

    assert await embed_pending(db, Watching(), alice) == 2
    assert in_use == [0]


async def test_a_new_embedding_model_re_embeds(db: Database, users: list[uuid.UUID]) -> None:
    alice, _ = users
    await _insert_evidence(db, alice, BULLETS[:2])
    await embed_pending(db, FakeEmbedder(model="old-model"), alice)
    assert await embed_pending(db, FakeEmbedder(model="new-model"), alice) == 2


async def test_embed_only_the_given_ids(db: Database, users: list[uuid.UUID]) -> None:
    alice, _ = users
    ids = await _insert_evidence(db, alice, BULLETS[:3])
    assert await embed_pending(db, FakeEmbedder(), alice, ids[:1]) == 1


async def test_hybrid_search_finds_the_right_bullets(db: Database, users: list[uuid.UUID]) -> None:
    alice, _ = users
    await _insert_evidence(db, alice, BULLETS)
    embedder = FakeEmbedder()
    await embed_pending(db, embedder, alice)

    results = await search(
        db,
        embedder,
        alice,
        ["Experience building REST APIs with Django", "PostgreSQL query performance", "Kotlin"],
    )

    assert results[0][0].text == BULLETS[0]
    assert results[0][0].vector_rank is not None and results[0][0].text_rank is not None
    assert results[1][0].text == BULLETS[1]
    assert all(len(r) <= 3 for r in results)


async def test_search_never_crosses_users_or_returns_archived_items(
    db: Database, users: list[uuid.UUID]
) -> None:
    alice, bob = users
    await _insert_evidence(db, alice, ["Built Kafka consumers in Go"], archived=True)
    await _insert_evidence(db, bob, ["Built Kafka consumers in Go"])
    embedder = FakeEmbedder()
    await embed_pending(db, embedder, alice)
    await embed_pending(db, embedder, bob)

    (alice_hits,) = await search(db, embedder, alice, ["Kafka consumers in Go"])
    (bob_hits,) = await search(db, embedder, bob, ["Kafka consumers in Go"])

    assert alice_hits == []
    assert [h.text for h in bob_hits] == ["Built Kafka consumers in Go"]


async def test_text_only_items_are_still_found(db: Database, users: list[uuid.UUID]) -> None:
    """Evidence whose embedding failed is still reachable through full-text search."""
    alice, _ = users
    await _insert_evidence(db, alice, ["Wrote Terraform modules for AWS ECS deployments"])
    (hits,) = await search(db, FakeEmbedder(), alice, ["Terraform"])
    assert [h.text for h in hits] == ["Wrote Terraform modules for AWS ECS deployments"]
    assert hits[0].vector_rank is None and hits[0].text_rank == 1


async def test_search_goes_by_words_when_google_wont_embed_the_query(
    db: Database, users: list[uuid.UUID]
) -> None:
    alice, bob = users
    await _insert_evidence(db, alice, BULLETS)
    await _insert_evidence(db, bob, ["Built Django APIs"])
    await embed_pending(db, FakeEmbedder(), alice)

    class UsedUp(FakeEmbedder):
        async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
            raise LLMRateLimited(daily=True)

    told: list[bool] = []
    (django, kotlin) = await search(
        db, UsedUp(), alice, ["Django REST APIs", "Kotlin"], by_words=lambda: told.append(True)
    )
    assert django[0].text == BULLETS[0]
    assert (django[0].vector_rank, django[0].text_rank) == (None, 1)
    assert "Built Django APIs" not in [h.text for h in django]  # Bob's
    assert kotlin == [] and told == [True]


async def test_endpoints_end_to_end(app: FastAPI, db: Database, users: list[uuid.UUID]) -> None:
    alice, _ = users
    app.state.db = Database(DB_URL, sslmode=None)
    app.state.embedder = FakeEmbedder()
    with TestClient(app) as client:  # one event loop for the app's pool, closed on exit
        add = client.post("/v1/embed", json={"user_id": str(alice)}, headers=service_headers())
        assert add.json() == {"embedded": 0, "model": "fake-embedding"}

        await _insert_evidence(db, alice, BULLETS[:2])
        add = client.post("/v1/embed", json={"user_id": str(alice)}, headers=service_headers())
        assert add.json()["embedded"] == 2

        found = client.post(
            "/v1/evidence/search",
            json={"user_id": str(alice), "queries": ["Django REST API"], "k": 1},
            headers=service_headers(),
        )
        assert found.status_code == 200
        [[hit]] = found.json()["results"]
        assert hit["text"] == BULLETS[0]
