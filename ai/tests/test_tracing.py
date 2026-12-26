# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tracing (Langfuse) and error reporting (Sentry): what leaves the service is masked."""

import json
import logging
import time
from typing import Any, TypedDict
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr

from shortlist_ai import observability, tracing
from shortlist_ai.settings import Settings

from .conftest import SECRET, WEB_ORIGIN

NAME = "Riya Fictional Sharma"
EMAIL = "riya.sharma@example.com"
PHONE = "+91 98765 43210"


def settings_with(**extra: Any) -> Settings:
    return Settings(_env_file=None, ai_jwt_secret=SECRET, web_origin=WEB_ORIGIN, **extra)


def test_contact_details_are_masked_but_ordinary_numbers_stay() -> None:
    text = (
        f"Reach {EMAIL} or {PHONE} or 9876543210, https://linkedin.com/in/riya and "
        "www.riya.dev. Shipped 2019-2023, cut p95 by 35% (from 1.2 s), saved ₹12,00,000, "
        "on 2026-12-07 10:30, 3.5 years. Or call +1 (415) 555-0100."
    )
    masked = tracing.mask_text(text, [])
    assert EMAIL not in masked and "98765" not in masked and "9876543210" not in masked
    assert "linkedin" not in masked and "riya.dev" not in masked
    assert masked.count("[email]") == 1 and masked.count("[phone]") == 3
    assert masked.endswith("Or call [phone].")
    assert masked.count("[link]") == 2
    kept_numbers = ("2019-2023", "35%", "1.2 s", "₹12,00,000", "2026-12-07 10:30", "3.5 years")
    for kept in kept_numbers:
        assert kept in masked


def test_names_are_masked_only_while_the_run_is_traced() -> None:
    run_id = uuid4()
    tracing.NAMES.add(run_id, NAME)
    try:
        masked = tracing.mask_text("Hi there, I'm Riya. RIYA SHARMA built it. Fictional.")
        assert "Riya" not in masked and "RIYA" not in masked and "SHARMA" not in masked
        assert masked.count("[name]") == 4
    finally:
        tracing.NAMES.remove(run_id)
    assert tracing.mask_text("I'm Riya.") == "I'm Riya."
    assert tracing.name_pattern("A B") is None  # nothing long enough to mask safely


class Bullet(BaseModel):
    text: str


def test_the_mask_walks_state_hashes_user_ids_and_drops_secrets() -> None:
    salt = tracing.salt_for(settings_with())
    user_id = str(uuid4())
    state = {
        "user_id": user_id,
        "job": {"description": f"Send CVs to {EMAIL}"},
        "pdf": {"path": "u/x.pdf", "share_token": "tok_abc123", "pages": 1},
        "header": {"phone_enc": "gAAAA-encrypted", "contact_email": EMAIL, "city": "Pune"},
        "content": [Bullet(text=f"Call {PHONE}"), ("tuple", 3)],
        "usage": {"input_tokens": 120, "output_tokens": 30},
        "deep": {"a": {"b": {"c": "fine"}}},
    }
    masked = tracing.make_mask(salt)(data=state)
    dumped = json.dumps(masked)
    assert user_id not in dumped and masked["user_id"] == tracing.hash_user(user_id, salt)
    assert masked["user_id"].startswith("u_") and len(masked["user_id"]) == 22
    assert masked["pdf"] == {"path": "u/x.pdf", "share_token": "[removed]", "pages": 1}
    assert masked["header"]["phone_enc"] == "[removed]"
    assert masked["header"]["contact_email"] == "[removed]"
    assert masked["header"]["city"] == "Pune"
    assert masked["job"]["description"] == "Send CVs to [email]"
    assert masked["content"] == [{"text": "Call [phone]"}, ["tuple", 3]]
    assert masked["usage"] == {"input_tokens": 120, "output_tokens": 30}  # counts stay
    assert masked["deep"]["a"]["b"]["c"] == "fine"


def test_user_hash_is_stable_and_keyed() -> None:
    one = tracing.salt_for(settings_with())
    other = tracing.salt_for(
        Settings(_env_file=None, ai_jwt_secret=SecretStr("another-secret-of-32-bytes-or-more!!"))
    )
    user_id = str(uuid4())
    assert tracing.hash_user(user_id, one) == tracing.hash_user(user_id, one)
    assert tracing.hash_user(user_id, one) != tracing.hash_user(user_id, other)


def test_prompt_version_names_the_commit_and_the_prompts() -> None:
    settings = settings_with(VERCEL_GIT_COMMIT_SHA="abcdef1234567890")
    version = tracing.prompt_version(settings)
    assert version.startswith("abcdef1-") and len(version) == len("abcdef1-") + 8
    assert len(tracing.prompts_hash()) == 12


def test_without_keys_nothing_is_traced() -> None:
    settings = settings_with()
    assert not settings.tracing_enabled
    assert tracing.client(settings) is None
    with tracing.segment(
        settings, run_id=uuid4(), user_id=uuid4(), kind="start", billing="trial"
    ) as traced:
        config = {"configurable": {"thread_id": "t"}}
        assert traced.callbacks == [] and traced.config(config) is config
    tracing.flush(settings)  # a no-op


def test_langfuse_base_url_reads_the_old_host_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com/")
    assert settings_with().langfuse_base_url == "https://us.cloud.langfuse.com"
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
    assert settings_with().langfuse_base_url == "https://cloud.langfuse.com"


class GraphState(TypedDict, total=False):
    user_id: str
    note: str
    reply: str


async def test_a_traced_run_reaches_langfuse_masked() -> None:
    """A real Langfuse client with an in-memory exporter, a real LangGraph graph and a
    LangChain model: the spans share the run's trace id, carry the hashed user id, and
    no name, email, phone number or raw user id appears anywhere in them."""
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langfuse import Langfuse
    from langgraph.graph import END, START, StateGraph
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    public_key = f"pk-lf-test-{uuid4().hex[:8]}"
    settings = settings_with(langfuse_public_key=public_key, langfuse_secret_key="sk-lf-test")
    exporter = InMemorySpanExporter()
    tracing._CLIENTS[public_key] = Langfuse(
        public_key=public_key,
        secret_key="sk-lf-test",
        base_url="http://127.0.0.1:9",
        mask=tracing.make_mask(tracing.salt_for(settings)),
        span_exporter=exporter,
    )
    model = FakeListChatModel(responses=[f"Hello {NAME}, write to {EMAIL} or {PHONE}."])

    async def draft(state: GraphState) -> GraphState:
        message = await model.ainvoke(f"{state['note']} for {NAME}")
        return {"reply": str(message.content)}

    graph = StateGraph(GraphState)
    graph.add_node("draft", draft)
    graph.add_edge(START, "draft")
    graph.add_edge("draft", END)
    compiled = graph.compile()

    run_id, user_id = uuid4(), uuid4()
    try:
        with tracing.segment(
            settings,
            run_id=run_id,
            user_id=user_id,
            kind="start",
            billing="trial",
            user_name=NAME,
        ) as traced:
            assert len(traced.callbacks) == 1
            out = await compiled.ainvoke(
                {"user_id": str(user_id), "note": f"Ping {EMAIL}"}, traced.config({})
            )
        assert NAME in out["reply"]  # the run itself is untouched
        tracing.flush(settings)
        spans = exporter.get_finished_spans()
    finally:
        tracing._CLIENTS.pop(public_key).shutdown()

    assert len(spans) >= 3  # the segment, the graph and its node, the model call
    assert {span.context.trace_id for span in spans} == {int(run_id.hex, 16)}
    dumped = json.dumps([dict(span.attributes or {}) for span in spans] + [s.name for s in spans])
    for secret in (NAME, "Riya", "Sharma", EMAIL, "98765", str(user_id)):
        assert secret not in dumped, secret
    assert "[name]" in dumped and "[email]" in dumped and "[phone]" in dumped
    expected_user = tracing.hash_user(str(user_id), tracing.salt_for(settings))
    assert any((s.attributes or {}).get("user.id") == expected_user for s in spans)
    assert any(s.name == "run.start" for s in spans)
    assert tracing.NAMES.patterns() == []


def test_sentry_scrub_removes_request_data_and_masks_messages() -> None:
    event: dict[str, Any] = {
        "user": {"id": "u1", "email": EMAIL},
        "request": {
            "url": "https://ai.example/runs/1",
            "data": {"resume": "text"},
            "cookies": {"s": "x"},
            "headers": {"Authorization": "Bearer t"},
            "query_string": "a=1",
        },
        "logentry": {"message": f"failed for {EMAIL}", "params": [EMAIL]},
        "exception": {"values": [{"type": "ValueError", "value": f"bad phone {PHONE}"}]},
        "breadcrumbs": {"values": [{"message": "see https://x.example/a", "data": {"k": 1}}]},
    }
    out = observability.scrub(event, {})
    assert "user" not in out
    assert out["request"] == {"url": "https://ai.example/runs/1"}
    assert out["logentry"] == {"message": "failed for [email]"}
    assert out["exception"]["values"][0]["value"] == "bad phone [phone]"
    assert out["breadcrumbs"]["values"][0] == {"message": "see [link]"}


def test_sentry_scrub_masks_a_gemini_key_in_a_chained_error() -> None:
    """Security audit, 2026-12-09: Google names a suspended key in its message, and
    a route's HTTPException carries that error as its cause."""
    key = "AI" + "za" + "Sy" + "k" * 33  # built here, so no key-shaped text in the source
    event: dict[str, Any] = {
        "exception": {
            "values": [
                {"type": "ClientError", "value": f"403 Consumer 'api_key:{key}' suspended"},
                {"type": "HTTPException", "value": "502: Our AI couldn't finish this step."},
            ]
        }
    }
    out = observability.scrub(event, {})
    assert key not in str(out)
    assert out["exception"]["values"][0]["value"] == "403 Consumer 'api_key:[key]' suspended"


def test_sentry_stays_off_without_a_dsn() -> None:
    assert observability.init_sentry(settings_with()) is False


def test_sentry_turns_errors_into_events_and_sends_no_logs() -> None:
    from sentry_sdk.integrations.logging import LoggingIntegration

    options = observability.sentry_options(
        settings_with(sentry_dsn="https://public@o0.ingest.example/1", VERCEL_GIT_COMMIT_SHA="abc")
    )
    assert options["auto_enabling_integrations"] is False and options["release"] == "abc"
    assert options["before_send"] is observability.scrub
    handler = next(i for i in options["integrations"] if isinstance(i, LoggingIntegration))
    assert handler._logs_handler is None
    assert handler._event_handler is not None and handler._event_handler.level == logging.ERROR


def test_sentry_data_collection_turns_off_everything_personal() -> None:
    from sentry_sdk.data_collection import _resolve

    resolved = _resolve(observability.DATA_COLLECTION)
    assert resolved["user_info"] is False and resolved["http_bodies"] == []
    assert resolved["cookies"]["mode"] == "off"
    assert resolved["http_headers"]["request"]["mode"] == "off"
    assert resolved["url_query_params"]["mode"] == "off"
    assert resolved["gen_ai"] == {"inputs": False, "outputs": False}
    assert resolved["stack_frame_variables"] is False
    assert resolved["database_query_data"] is False


def test_responses_carry_a_request_id(client: TestClient) -> None:
    first = client.get("/health")
    assert len(first.headers["x-request-id"]) == 32
    vercel = client.get("/health", headers={"x-vercel-id": "bom1::abc12-1765000000000-xyz"})
    assert vercel.headers["x-request-id"] == "bom1::abc12-1765000000000-xyz"
    odd = client.get("/health", headers={"x-vercel-id": "bad id\nwith newline"})
    assert odd.headers["x-request-id"] != "bad id\nwith newline"


def test_logs_are_json_with_the_request_id(capsys: pytest.CaptureFixture[str]) -> None:
    import structlog

    observability.configure_logging()
    handler = next(
        h
        for h in logging.getLogger().handlers
        if isinstance(h.formatter, structlog.stdlib.ProcessorFormatter)
    )
    record = logging.LogRecord(
        "shortlist_ai.x", logging.INFO, __file__, 1, "hello %s", ("n",), None
    )
    tokens = structlog.contextvars.bind_contextvars(request_id="rid-1")
    try:
        line = json.loads(handler.format(record))
    finally:
        structlog.contextvars.reset_contextvars(**tokens)
    assert line["event"] == "hello n" and line["request_id"] == "rid-1"
    assert line["level"] == "info" and line["logger"] == "shortlist_ai.x"


def test_a_long_run_of_letters_is_cleaned_quickly() -> None:
    started = time.process_time()
    text = "a" * 200_000
    assert tracing.EMAIL.sub("[email]", f"{text} asha.v+x@example.com") == f"{text} [email]"
    assert time.process_time() - started < 2
