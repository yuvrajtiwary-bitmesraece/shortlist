# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from shortlist_ai import llm as llm_module
from shortlist_ai.llm import (
    FakeLLM,
    GeminiLLM,
    Generation,
    LLMBadOutput,
    LLMError,
    LLMKeyInvalid,
    LLMOverloaded,
    LLMRateLimited,
    ModelRouter,
    RateLimitHit,
    RetryingLLM,
    TransientError,
    daily_quota_hit,
    get_llm,
    google_reason,
    next_pacific_midnight,
    retry_delay_seconds,
    without_nul,
)
from shortlist_ai.settings import Settings

from .conftest import SECRET


class Answer(BaseModel):
    text: str


@pytest.fixture
def router(settings: Settings) -> ModelRouter:
    return ModelRouter(settings)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Sleeps are recorded, not slept; the retry budget's clock moves by them."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(llm_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(llm_module, "_now", lambda: sum(slept))
    return slept


@pytest.fixture(autouse=True)
def fresh_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """No daily limit remembered from another test."""
    monkeypatch.setattr(llm_module, "_SPENT_FOR_DAY", {})


MAIN, FALLBACK = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
SPARE_1, SPARE_2 = "gemini-3.6-flash", "gemini-3-flash-preview"
EVERY_MODEL = [MAIN, FALLBACK, SPARE_1, SPARE_2]


def test_pipeline_tasks_use_the_main_model_then_the_fallback_then_the_spares(
    router: ModelRouter,
) -> None:
    assert router.model_for("draft_resume") == MAIN
    assert router.models_for("draft_resume") == EVERY_MODEL


def test_spares_can_be_turned_off() -> None:
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_models_spare=[])
    assert ModelRouter(settings).models_for("parse_job") == [MAIN, FALLBACK]


def test_judge_is_a_different_model_without_fallback(router: ModelRouter) -> None:
    assert router.model_for("eval_judge") == "gemma-4-31b-it"
    assert router.model_for("eval_judge") != router.model_for("draft_resume")
    assert router.models_for("eval_judge") == ["gemma-4-31b-it"]


# --- FakeLLM ---


async def test_fake_llm_replies_in_order_validates_and_records_calls() -> None:
    llm = FakeLLM({"parse_job": [{"text": "first"}, {"text": "second"}]})
    first = await llm.structured("parse_job", Answer, "sys", "job", max_output_tokens=10)
    second = await llm.structured("parse_job", Answer, "sys", "job", max_output_tokens=10)
    assert (first.value.text, second.value.text) == ("first", "second")
    assert llm.calls == [("parse_job", "sys", "job"), ("parse_job", "sys", "job")]


async def test_fake_llm_refuses_unscripted_calls() -> None:
    llm = FakeLLM()
    llm.add("why_me", {"text": "scripted"})
    await llm.structured("why_me", Answer, "s", "u", max_output_tokens=10)
    with pytest.raises(LookupError, match="no scripted reply for 'why_me'"):
        await llm.structured("why_me", Answer, "s", "u", max_output_tokens=10)


async def test_fake_llm_can_raise_scripted_errors() -> None:
    llm = FakeLLM({"fit_check": [LLMRateLimited()]})
    with pytest.raises(LLMRateLimited):
        await llm.structured("fit_check", Answer, "s", "u", max_output_tokens=10)


async def test_fake_mode_answers_extraction_with_the_synthetic_profile(settings: Settings) -> None:
    from shortlist_ai.profile.schema import ProfileExtraction

    client = get_llm(settings)
    assert isinstance(client, FakeLLM)
    result = await client.structured(
        "extract_profile", ProfileExtraction, "s", "u", max_output_tokens=10
    )
    assert result.value.experiences[0].org == "Acme Payments"  # a fictional company


def test_real_mode_needs_a_key() -> None:
    real = Settings(_env_file=None, ai_jwt_secret=SECRET, llm_mode="real")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        get_llm(real)


def test_real_mode_builds_the_gemini_client_without_network() -> None:
    real = Settings(_env_file=None, ai_jwt_secret=SECRET, llm_mode="real", gemini_api_key="k")
    assert isinstance(get_llm(real), GeminiLLM)


# --- Retry and fallback policy (spec 8) ---


class ScriptedSDK(RetryingLLM):
    """RetryingLLM with a scripted `_call_once`: each outcome is an exception to raise or
    a string to answer with."""

    def __init__(self, router: ModelRouter, outcomes: list[object], budget_s: float = 45.0) -> None:
        super().__init__(router, budget_s=budget_s)
        self.outcomes = outcomes
        self.models: list[str] = []

    async def _call_once(self, model, schema, system, user, max_output_tokens):
        self.models.append(model)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return Generation(value=schema(text=outcome), model=model)


async def call(sdk: ScriptedSDK) -> Generation[Answer]:
    return await sdk.structured("parse_job", Answer, "s", "u", max_output_tokens=10)


async def test_short_retry_delay_is_honoured_on_the_same_model(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(3.0), "ok"])
    result = await call(sdk)
    assert result.model == "gemini-3.5-flash-lite"
    assert sdk.models == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]
    assert no_sleep == [3.0]


async def test_long_retry_delay_switches_to_the_fallback_model(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(3600.0), "ok"])
    result = await call(sdk)
    assert result.model == "gemini-3.1-flash-lite"
    assert no_sleep == []  # never waits an hour inside a request


async def test_rate_limited_everywhere_fails_with_a_plain_message(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(None)] * 4)
    with pytest.raises(LLMRateLimited) as info:
        await call(sdk)
    assert "busy" in info.value.message
    assert sdk.models == EVERY_MODEL


async def test_an_overloaded_model_hands_over_to_the_next_at_once(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    sdk = ScriptedSDK(router, [TransientError("503"), TransientError("503"), "ok"])
    result = await call(sdk)
    assert result.model == SPARE_1
    assert sdk.models == [MAIN, FALLBACK, SPARE_1]
    assert no_sleep == []  # no pause while a model is still untried


async def test_after_a_round_of_overloaded_models_it_pauses_and_goes_round_again(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    sdk = ScriptedSDK(router, [TransientError("503")] * 5 + ["ok"])
    result = await call(sdk)
    assert result.model == FALLBACK
    assert sdk.models == [*EVERY_MODEL, MAIN, FALLBACK]
    assert no_sleep == [1.0]


async def test_overloaded_for_the_whole_budget_says_so(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    """Production, 2026-12-07: both Flash-Lite models answered "high demand" for 34 s
    on end, so every model gets its turns until the budget runs out."""
    sdk = ScriptedSDK(router, [TransientError("503")] * 28)
    with pytest.raises(LLMOverloaded) as info:
        await call(sdk)
    assert "overloaded" in info.value.message and "quota" in info.value.message
    assert no_sleep == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]  # 31 s; one more would end past 45
    assert sdk.models == EVERY_MODEL * 7


async def test_a_spare_out_of_requests_doesnt_turn_an_overload_into_busy(
    router: ModelRouter,
) -> None:
    """A spare's 20 requests a day run out fast; the user's quota is fine."""
    overloaded: list[object] = [TransientError("503")] * 2
    sdk = ScriptedSDK(
        router, [*overloaded, RateLimitHit(None), RateLimitHit(None), *overloaded * 9]
    )
    with pytest.raises(LLMOverloaded):
        await call(sdk)
    assert SPARE_1 not in sdk.models[3:] and SPARE_2 not in sdk.models[4:]


async def test_an_answer_outside_the_schema_tries_the_next_model(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [LLMBadOutput(), "ok"])
    result = await call(sdk)
    assert result.model == FALLBACK


async def test_answers_outside_the_schema_everywhere_say_so(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [LLMBadOutput()] * 4)
    with pytest.raises(LLMBadOutput):
        await call(sdk)
    assert sdk.models == EVERY_MODEL


async def test_a_call_that_never_answers_is_cut_at_the_budget(
    router: ModelRouter, no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_module, "MIN_ATTEMPT_S", 0.05)  # a real timeout: keep it short
    monkeypatch.setattr(llm_module, "_now", time.monotonic)  # and a real clock

    class Hanging(ScriptedSDK):
        async def _call_once(self, model, schema, system, user, max_output_tokens):
            self.models.append(model)
            await asyncio.Event().wait()  # never set

    sdk = Hanging(router, [], budget_s=0.05)
    with pytest.raises(LLMOverloaded):
        await call(sdk)
    assert sdk.models == ["gemini-3.5-flash-lite"]  # no time left for another attempt


async def test_a_rate_limit_and_an_overload_still_reach_an_answer(
    router: ModelRouter, no_sleep: list[float]
) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(3600.0), TransientError("503"), "ok"])
    result = await call(sdk)
    assert result.model == SPARE_1
    assert sdk.models == [MAIN, FALLBACK, SPARE_1]  # the rate-limited model is dropped
    assert no_sleep == []


async def test_invalid_key_is_not_retried(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [LLMKeyInvalid()])
    with pytest.raises(LLMKeyInvalid):
        await call(sdk)
    assert sdk.models == ["gemini-3.5-flash-lite"]


async def test_judge_has_no_fallback(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(None)])
    with pytest.raises(LLMRateLimited):
        await sdk.structured("eval_judge", Answer, "s", "u", max_output_tokens=10)
    assert sdk.models == ["gemma-4-31b-it"]


# --- Retry delay parsing ---


class FakeClientError(Exception):
    """Shaped like google.genai.errors.ClientError for a 429 (google.rpc.RetryInfo)."""

    def __init__(self) -> None:
        super().__init__("429 RESOURCE_EXHAUSTED")
        self.details = {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.QuotaFailure"},
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"},
                ],
            }
        }


def test_retry_delay_from_the_structured_error_details() -> None:
    wrapper = RuntimeError("Error calling model")
    wrapper.__cause__ = FakeClientError()
    assert retry_delay_seconds(wrapper) == 17.0


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("... 'retryDelay': '42s' ...", 42.0),
        ("[retry_delay { seconds: 9 }]", 9.0),
        ("Please retry in 1.5s.", 1.5),
        ("quota exceeded", None),
    ],
)
def test_retry_delay_from_error_text(message: str, expected: float | None) -> None:
    assert retry_delay_seconds(RuntimeError(message)) == expected


# --- Google's 4xx answers through langchain-google-genai (GeminiLLM._call_once) ---

FIXTURES = Path(__file__).parent / "fixtures" / "gemini"


def refused(code: int, body: dict[str, Any]) -> Exception:
    """What langchain-google-genai 4.5 raises for a Google 4xx: its own client-error
    type (GoogleInvalidRequestError for a 400), chained to google.genai's ClientError."""
    from google.genai import errors
    from langchain_google_genai.chat_models import _handle_client_error

    try:
        _handle_client_error(errors.ClientError(code, body), {"model": "m"})
    except Exception as exc:  # it always raises
        return exc
    raise AssertionError("expected an exception")


def gemini_answering(monkeypatch: pytest.MonkeyPatch, outcomes: list[object]) -> GeminiLLM:
    """A GeminiLLM whose chat model raises or answers from `outcomes`, without network."""

    class Runnable:
        async def ainvoke(self, _messages: Any) -> Any:
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return {"parsed": Answer(text=str(outcome)), "raw": None}

    class Chat:
        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> Runnable:
            return Runnable()

    real = Settings(_env_file=None, ai_jwt_secret=SECRET, llm_mode="real", gemini_api_key="k")
    client = GeminiLLM(real, "k")
    monkeypatch.setattr(client, "_chat", lambda _model, _max: Chat())
    return client


async def test_a_bad_key_400_is_reported_as_an_invalid_key(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.loads((FIXTURES / "error_400_key_invalid.json").read_text("utf-8"))
    outcomes: list[object] = [refused(400, body)]
    client = gemini_answering(monkeypatch, outcomes)
    with pytest.raises(LLMKeyInvalid):
        await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert outcomes == []  # not retried, no fallback


async def test_another_400_is_logged_tries_every_model_then_fails_plainly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    body = {
        "error": {
            "code": 400,
            "message": "Thinking level is not supported for this model.",
            "status": "INVALID_ARGUMENT",
        }
    }
    outcomes: list[object] = [refused(400, body)] * 4
    client = gemini_answering(monkeypatch, outcomes)
    with pytest.raises(LLMError) as info:
        await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert type(info.value) is LLMError  # a plain "couldn't finish", not a key problem
    assert outcomes == []  # each model once
    logged = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(logged) == 4
    assert "INVALID_ARGUMENT: Thinking level is not supported" in logged[0]
    for line, model in zip(logged, EVERY_MODEL, strict=True):
        assert f"model={model} " in line


async def test_a_400_on_the_main_model_can_succeed_on_the_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = {"error": {"code": 400, "message": "bad parameter", "status": "INVALID_ARGUMENT"}}
    client = gemini_answering(monkeypatch, [refused(400, body), "ok"])
    result = await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert (result.value.text, result.model) == ("ok", "gemini-3.1-flash-lite")


async def test_a_403_logs_googles_reason_and_reports_an_invalid_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Production, 2026-12-08: a new app key got 403 and the logs didn't say why."""
    body = {
        "error": {
            "code": 403,
            "message": "Generative Language API has not been used in project 123 before.",
            "status": "PERMISSION_DENIED",
        }
    }
    outcomes: list[object] = [refused(403, body)]
    client = gemini_answering(monkeypatch, outcomes)
    with pytest.raises(LLMKeyInvalid):
        await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    logged = [r.getMessage() for r in caplog.records if "key refused" in r.getMessage()]
    assert len(logged) == 1
    assert "PERMISSION_DENIED: Generative Language API has not been used" in logged[0]


def test_google_reason_never_carries_a_key() -> None:
    key = "AI" + "za" + "Sy" + "x" * 33  # built here, so no key-shaped text in the source
    new_key = "AQ" + "." + "y" * 50
    body = {
        "error": {
            "code": 403,
            "message": f"Consumer 'api_key:{key}' has been suspended. Also {new_key}.",
            "status": "PERMISSION_DENIED",
        }
    }
    reason = google_reason(refused(403, body))
    assert key not in reason and new_key not in reason
    assert "Consumer 'api_key:[key]' has been suspended" in reason


def test_google_reason_is_short_and_names_the_status() -> None:
    body = {"error": {"code": 404, "message": "x" * 1000, "status": "NOT_FOUND"}}
    reason = google_reason(refused(404, body))
    assert reason.startswith("NOT_FOUND: x")
    assert len(reason) < 320


async def test_a_503_is_logged_with_googles_message_and_retried(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from google.genai import errors
    from langchain_google_genai.chat_models import _handle_server_error

    body = {
        "error": {
            "code": 503,
            "message": "The model is overloaded. Please try again later.",
            "status": "UNAVAILABLE",
        }
    }
    try:
        _handle_server_error(errors.ServerError(503, body))
    except Exception as exc:  # it always raises
        overloaded = exc
    client = gemini_answering(monkeypatch, [overloaded, "ok"])
    caplog.set_level("INFO")
    result = await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert result.model == "gemini-3.1-flash-lite"  # the next try goes to the other model
    logged = [r.getMessage() for r in caplog.records if "transient" in r.getMessage()]
    assert "UNAVAILABLE: The model is overloaded" in logged[0]


# --- Daily quotas, spares the key can't use, reused clients ---

PER_DAY = {
    "error": {
        "code": 429,
        "message": "You exceeded your current quota.",
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [
                    {
                        "quotaMetric": "generativelanguage.googleapis.com/"
                        "generate_content_free_tier_requests",
                        "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                    }
                ],
            },
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"},
        ],
    }
}


def test_a_per_day_429_is_told_apart_from_a_per_minute_one() -> None:
    assert daily_quota_hit(refused(429, PER_DAY))
    per_minute = json.loads(json.dumps(PER_DAY).replace("PerDay", "PerMinute"))
    assert not daily_quota_hit(refused(429, per_minute))


async def test_a_model_out_for_the_day_is_skipped_until_googles_midnight(
    router: ModelRouter, no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_800_000_000.0]
    monkeypatch.setattr(llm_module, "_wall", lambda: clock[0])
    sdk = ScriptedSDK(router, [RateLimitHit(7.0, daily=True), "ok", "ok"])
    assert (await call(sdk)).model == FALLBACK
    assert no_sleep == []  # a 7 s wait wouldn't bring a daily quota back
    assert (await call(sdk)).model == FALLBACK  # the main model isn't asked again today
    assert sdk.models == [MAIN, FALLBACK, FALLBACK]

    clock[0] = next_pacific_midnight(clock[0])
    sdk.outcomes = ["ok"]
    assert (await call(sdk)).model == MAIN  # a new day on Google's clock


async def test_daily_limits_are_remembered_per_key(router: ModelRouter) -> None:
    spent = ScriptedSDK(router, [RateLimitHit(None, daily=True), "ok"])
    await call(spent)
    other = ScriptedSDK(router, ["ok"])
    other._key = "another key"
    assert (await call(other)).model == MAIN


async def test_main_and_fallback_out_for_the_day_say_busy(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(None, daily=True)] * 2 + [LLMBadOutput()] * 2)
    with pytest.raises(LLMRateLimited):
        await call(sdk)
    sdk.outcomes = [LLMBadOutput()] * 2
    with pytest.raises(LLMRateLimited):  # still busy, without asking either again
        await call(sdk)
    assert sdk.models[4:] == [SPARE_1, SPARE_2]


async def test_a_403_on_a_spare_drops_that_model_and_keeps_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A preview model can be closed to a key that works fine on the others: that must
    never mark the user's key as rejected."""
    body = json.loads((FIXTURES / "error_403_denied.json").read_text("utf-8"))
    outcomes: list[object] = [
        TransientError("503"),
        TransientError("503"),
        refused(403, body),
        "ok",
    ]
    client = gemini_answering(monkeypatch, outcomes)
    result = await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert result.model == SPARE_2


async def test_a_403_on_the_main_model_still_means_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = json.loads((FIXTURES / "error_403_denied.json").read_text("utf-8"))
    outcomes: list[object] = [refused(403, body), "ok"]
    client = gemini_answering(monkeypatch, outcomes)
    with pytest.raises(LLMKeyInvalid):
        await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert outcomes == ["ok"]  # not retried on another model


async def test_a_daily_429_from_google_is_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gemini_answering(monkeypatch, [refused(429, PER_DAY), "ok"])
    result = await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert result.model == FALLBACK
    assert (client._key, MAIN) in llm_module._SPENT_FOR_DAY


async def test_chat_clients_are_reused_within_an_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = Settings(_env_file=None, ai_jwt_secret=SECRET, llm_mode="real", gemini_api_key="k")
    client = GeminiLLM(real, "k")
    built: list[tuple[str, int]] = []

    def new_chat(model: str, tokens: int) -> Any:
        built.append((model, tokens))
        return object()

    monkeypatch.setattr(client, "_new_chat", new_chat)
    first = client._chat(MAIN, 100)
    assert client._chat(MAIN, 100) is first
    client._chat(MAIN, 200)
    client._chat(FALLBACK, 100)
    assert built == [(MAIN, 100), (MAIN, 200), (FALLBACK, 100)]


@pytest.mark.parametrize(
    "dropped",
    [
        lambda: httpx.ConnectError("connection refused"),
        lambda: httpx.RemoteProtocolError("peer closed connection without a response"),
        lambda: httpx.ReadTimeout("no answer in time"),
    ],
)
async def test_a_dropped_connection_is_tried_again_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float], dropped: Any
) -> None:
    """Not Google's answer: the connection failed. Before, it escaped every handler and
    the step failed at once; now it's tried again like a 503."""
    client = gemini_answering(monkeypatch, [dropped(), "ok"])
    result = await client.structured("extract_profile", Answer, "s", "u", max_output_tokens=10)
    assert result.model == FALLBACK


async def test_a_per_minute_limit_isnt_called_a_daily_one(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(None)] * 4)
    with pytest.raises(LLMRateLimited) as info:
        await call(sdk)
    assert not info.value.daily


async def test_main_and_fallback_out_for_the_day_is_a_daily_limit(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [RateLimitHit(None, daily=True)] * 2 + [LLMBadOutput()] * 2)
    with pytest.raises(LLMRateLimited) as first:
        await call(sdk)
    sdk.outcomes = [LLMBadOutput()] * 2
    with pytest.raises(LLMRateLimited) as later:  # remembered: neither is asked again
        await call(sdk)
    assert first.value.daily and later.value.daily


async def test_one_main_model_out_for_the_day_and_one_busy_isnt_daily(router: ModelRouter) -> None:
    sdk = ScriptedSDK(
        router, [RateLimitHit(None, daily=True), RateLimitHit(None)] + [LLMBadOutput()] * 2
    )
    with pytest.raises(LLMRateLimited) as info:
        await call(sdk)
    assert not info.value.daily  # the fallback's limit passes in a minute


async def test_a_model_that_hangs_leaves_time_for_the_next(
    router: ModelRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_module, "MIN_ATTEMPT_S", 0.01)
    monkeypatch.setattr(llm_module, "_now", time.monotonic)

    class Hanging(ScriptedSDK):
        async def _call_once(self, model, schema, system, user, max_output_tokens):
            if model == MAIN:
                self.models.append(model)
                await asyncio.Event().wait()  # never set
            return await super()._call_once(model, schema, system, user, max_output_tokens)

    sdk = Hanging(router, ["ok"], budget_s=0.6)
    assert (await call(sdk)).model == FALLBACK
    assert sdk.models == [MAIN, FALLBACK]


def test_an_answer_never_carries_a_nul_character() -> None:
    """Valid JSON, and Postgres refuses the whole row for it."""

    class Lines(BaseModel):
        title: str
        lines: list[Answer]
        extra: dict[str, str | None]

    odd = Lines(
        title="SD\x00E", lines=[Answer(text="\x00a\\u0000")], extra={"k": "\x00", "n": None}
    )
    clean = without_nul(odd)
    assert (clean.title, clean.lines[0].text) == ("SDE", "a\\u0000")
    assert clean.extra == {"k": "", "n": None}
    fine = Lines(title="SDE", lines=[], extra={})
    assert without_nul(fine) is fine
