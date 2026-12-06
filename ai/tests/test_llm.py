import pytest

from shortlist_ai.llm import FakeLLM, ModelRouter, get_llm
from shortlist_ai.settings import Settings

from .conftest import SECRET


@pytest.fixture
def router(settings: Settings) -> ModelRouter:
    return ModelRouter(settings)


def test_pipeline_tasks_use_the_main_model_with_a_fallback(router: ModelRouter) -> None:
    assert router.model_for("draft_resume") == "gemini-3.5-flash-lite"
    assert router.fallback_for("draft_resume") == "gemini-3.1-flash-lite"


def test_judge_is_a_different_model_without_fallback(router: ModelRouter) -> None:
    assert router.model_for("eval_judge") == "gemma-4-31b-it"
    assert router.model_for("eval_judge") != router.model_for("draft_resume")
    assert router.fallback_for("eval_judge") is None


async def test_fake_llm_replies_in_order_and_records_calls() -> None:
    llm = FakeLLM({"parse_job": ["first", "second"]})
    assert await llm.generate("parse_job", "job text") == "first"
    assert await llm.generate("parse_job", "job text") == "second"
    assert llm.calls == [("parse_job", "job text"), ("parse_job", "job text")]


async def test_fake_llm_refuses_unscripted_calls() -> None:
    llm = FakeLLM()
    llm.add("why_me", "scripted")
    assert await llm.generate("why_me", "p") == "scripted"
    with pytest.raises(LookupError, match="no scripted reply for 'why_me'"):
        await llm.generate("why_me", "p")


def test_fake_mode_gives_the_fake_client(settings: Settings) -> None:
    assert isinstance(get_llm(settings), FakeLLM)


def test_real_mode_is_not_built_yet() -> None:
    real = Settings(_env_file=None, ai_jwt_secret=SECRET, llm_mode="real")
    with pytest.raises(NotImplementedError):
        get_llm(real)
