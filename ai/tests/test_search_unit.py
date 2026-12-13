# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import math
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shortlist_ai import llm as llm_module
from shortlist_ai.embed import embedder as embedder_module
from shortlist_ai.embed.embedder import FakeEmbedder, GeminiEmbedder, with_prefix
from shortlist_ai.embed.search import or_query, rrf
from shortlist_ai.llm import LLMOverloaded
from shortlist_ai.settings import Settings

from .conftest import SECRET, service_headers


def row(rank_v: int | None, rank_t: int | None, name: str = "") -> dict[str, Any]:
    return {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, name or f"{rank_v}-{rank_t}"),
        "text": name,
        "source": "resume_bullet",
        "source_ref": name,
        "url": "",
        "vector_rank": rank_v,
        "text_rank": rank_t,
    }


def test_rrf_scores_are_sums_of_reciprocal_ranks() -> None:
    hits = rrf([row(1, 3, "both"), row(2, None, "vector"), row(None, 1, "text")])
    assert [h.text for h in hits] == ["both", "text", "vector"]
    assert math.isclose(hits[0].score, 1 / 61 + 1 / 63)
    assert math.isclose(hits[1].score, 1 / 61)
    assert math.isclose(hits[2].score, 1 / 62)


def test_rrf_keeps_the_top_k_and_breaks_ties_by_vector_rank() -> None:
    hits = rrf([row(None, 2, "text-2"), row(2, None, "vec-2"), row(5, 5, "both-5")], top=2)
    assert [h.text for h in hits] == ["both-5", "vec-2"]  # 2/65 > 1/62; then the tie


def test_rrf_handles_no_rows() -> None:
    assert rrf([]) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("REST APIs in Django", "REST or APIs or in or Django"),
        ('"exact phrase" -excluded', "exact or phrase or excluded"),
        ("C++ and C#; Node.js.", "C++ or and or C# or Node.js"),
        ("this or that", "this or that"),
    ],
)
def test_or_query_turns_a_sentence_into_any_word_search(text: str, expected: str) -> None:
    assert or_query(text) == expected


def test_fake_embedder_puts_shared_words_close_together() -> None:
    fake = FakeEmbedder()
    a, b = fake.vector("django rest api"), fake.vector("rest api in django")
    c = fake.vector("terraform modules")

    def cos(u: list[float], v: list[float]) -> float:
        return sum(x * y for x, y in zip(u, v, strict=True))

    assert cos(a, a) > 0.999
    assert cos(a, b) > 0.8  # 3 shared words out of 3 and 4
    assert cos(a, c) < 0.2


def test_prefixes_match_the_model_docs() -> None:
    assert with_prefix("Built X", "document") == "title: none | text: Built X"
    assert with_prefix("Django", "query") == "task: search result | query: Django"


class FakeModels:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def embed_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
        self.requests.append({"model": model, "contents": contents, "config": config})

        class Embedding:
            def __init__(self) -> None:
                self.values = [0.1] * config.output_dimensionality

        class Response:
            def __init__(self) -> None:
                self.embeddings = [Embedding() for _ in contents]

        return Response()


class FakeClient:
    last: "FakeClient"

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.models = FakeModels()
        FakeClient.last = self

        class Aio:
            models = self.models

            async def aclose(self) -> None:
                return None

        self.aio = Aio()


async def test_gemini_embedder_sends_one_content_per_text_in_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google import genai
    from google.genai import types

    monkeypatch.setattr(genai, "Client", FakeClient)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    embedder = GeminiEmbedder(settings, "k")
    texts = [f"bullet {i}" for i in range(embedder_module.BATCH_SIZE + 5)]

    vectors = await embedder.embed(texts, "document")

    assert len(vectors) == len(texts)
    requests = FakeClient.last.models.requests
    assert [len(r["contents"]) for r in requests] == [embedder_module.BATCH_SIZE, 5]
    first = requests[0]["contents"][0]
    # Each text is its own Content (a plain list of strings would be ONE vector).
    assert isinstance(first, types.Content) and first.parts
    assert first.parts[0].text == "title: none | text: bullet 0"
    assert requests[0]["config"].output_dimensionality == 768
    assert requests[0]["model"] == "gemini-embedding-2"


async def test_gemini_embedder_keeps_its_client_between_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google import genai

    built: list[FakeClient] = []

    class Counted(FakeClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            built.append(self)

    monkeypatch.setattr(genai, "Client", Counted)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    embedder = GeminiEmbedder(settings, "k")
    await embedder.embed(["a"], "query")
    await embedder.embed(["b"], "document")
    assert len(built) == 1  # no new client (and TLS handshake) per call
    assert len(built[0].models.requests) == 2


async def test_gemini_embedder_refuses_an_aggregated_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google import genai

    class OneVector(FakeModels):
        async def embed_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
            response = await super().embed_content(model=model, contents=contents, config=config)
            response.embeddings = response.embeddings[:1]
            return response

    class Client(FakeClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.aio.models = OneVector()

    monkeypatch.setattr(genai, "Client", Client)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    with pytest.raises(RuntimeError, match="expected 2 vectors"):
        await GeminiEmbedder(settings, "k").embed(["a", "b"], "document")


OVERLOADED = {
    "error": {
        "code": 503,
        "message": "This model is currently experiencing high demand.",
        "status": "UNAVAILABLE",
    }
}


@pytest.fixture
def overloaded_then(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A client whose first `failures` embed calls answer 503 "high demand"; sleeps are
    recorded, and the retry budget's clock moves by them."""
    from google import genai
    from google.genai import errors

    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(llm_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(llm_module, "_now", lambda: sum(slept))

    def install(failures: int) -> list[float]:
        class Busy(FakeModels):
            async def embed_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
                if len(slept) < failures:
                    raise errors.ServerError(503, OVERLOADED)
                return await super().embed_content(model=model, contents=contents, config=config)

        class Client(FakeClient):
            def __init__(self, **kwargs: Any) -> None:
                super().__init__(**kwargs)
                self.aio.models = Busy()

        monkeypatch.setattr(genai, "Client", Client)
        return slept

    return install


async def test_gemini_embedder_waits_out_an_overloaded_answer(overloaded_then: Any) -> None:
    slept = overloaded_then(2)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    vectors = await GeminiEmbedder(settings, "k").embed(["a", "b"], "document")
    assert len(vectors) == 2
    assert slept == [1.0, 2.0]


async def test_gemini_embedder_overloaded_for_the_whole_budget_says_so(
    overloaded_then: Any,
) -> None:
    slept = overloaded_then(100)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    with pytest.raises(LLMOverloaded):
        await GeminiEmbedder(settings, "k").embed(["a"], "document")
    assert sum(slept) <= settings.llm_retry_budget_s


def test_evidence_endpoints_need_a_database(client: TestClient) -> None:
    body = {"user_id": str(uuid.uuid4()), "queries": ["django"]}
    response = client.post("/v1/evidence/search", json=body, headers=service_headers())
    assert response.status_code == 503


def test_evidence_endpoints_are_service_only(app: FastAPI, client: TestClient) -> None:
    from .conftest import bearer, make_token

    body = {"user_id": str(uuid.uuid4()), "queries": ["django"]}
    response = client.post("/v1/evidence/search", json=body, headers=bearer(make_token()))
    assert response.status_code == 403
    response = client.post("/v1/embed", json={"user_id": body["user_id"]})
    assert response.status_code == 401
