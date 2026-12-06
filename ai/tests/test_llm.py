import pytest
from pydantic import BaseModel

from shortlist_ai import llm as llm_module
from shortlist_ai.llm import (
    FakeLLM,
    GeminiLLM,
    Generation,
    LLMError,
    LLMKeyInvalid,
    LLMRateLimited,
    ModelRouter,
    RateLimitHit,
    RetryingLLM,
    TransientError,
    get_llm,
    retry_delay_seconds,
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
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(llm_module.asyncio, "sleep", fake_sleep)
    return slept


def test_pipeline_tasks_use_the_main_model_with_a_fallback(router: ModelRouter) -> None:
    assert router.model_for("draft_resume") == "gemini-3.5-flash-lite"
    assert router.fallback_for("draft_resume") == "gemini-3.1-flash-lite"


def test_judge_is_a_different_model_without_fallback(router: ModelRouter) -> None:
    assert router.model_for("eval_judge") == "gemma-4-31b-it"
    assert router.model_for("eval_judge") != router.model_for("draft_resume")
    assert router.fallback_for("eval_judge") is None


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

    def __init__(self, router: ModelRouter, outcomes: list[object]) -> None:
        super().__init__(router)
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
    sdk = ScriptedSDK(router, [RateLimitHit(None), RateLimitHit(None)])
    with pytest.raises(LLMRateLimited) as info:
        await call(sdk)
    assert "busy" in info.value.message
    assert sdk.models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]


async def test_transient_errors_retry_once_then_fall_back(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [TransientError("503"), TransientError("503"), "ok"])
    result = await call(sdk)
    assert result.model == "gemini-3.1-flash-lite"


async def test_transient_errors_everywhere_raise_llm_error(router: ModelRouter) -> None:
    sdk = ScriptedSDK(router, [TransientError("x")] * 4)
    with pytest.raises(LLMError) as info:
        await call(sdk)
    assert not isinstance(info.value, LLMRateLimited)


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
