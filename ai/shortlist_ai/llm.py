"""Model routing and LLM clients (spec 3.6 and 3.17).

All LLM calls in Shortlist go through here, so keys, quotas and model choice live
in one place. This is the Block 1 stub: the routing table, plus the fake client that
tests and CI use (LLM_MODE=fake). The real Gemini client arrives in Block 2, with
the first AI feature.
"""

from typing import Literal, Protocol

from .settings import Settings

Task = Literal[
    "extract_profile",
    "parse_job",
    "fit_check",
    "draft_resume",
    "verify_claims",
    "why_me",
    "answer_questions",
    "followup",
    "eval_judge",
]


class ModelRouter:
    """Which model handles which task. The judge is deliberately a different model
    from the writer, so it doesn't share the writer's blind spots."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def model_for(self, task: Task) -> str:
        if task == "eval_judge":
            return self._settings.gemini_model_judge
        return self._settings.gemini_model_main

    def fallback_for(self, task: Task) -> str | None:
        """Used after rate limits on the main model. The judge has no fallback."""
        if task == "eval_judge":
            return None
        return self._settings.gemini_model_fallback


class LLMClient(Protocol):
    async def generate(self, task: Task, prompt: str) -> str: ...


class FakeLLM:
    """Scripted replies, in order, per task. Asking for a reply that wasn't scripted is
    an error, so a missing fixture can never quietly make a test pass."""

    def __init__(self, script: dict[Task, list[str]] | None = None) -> None:
        self._script: dict[Task, list[str]] = {k: list(v) for k, v in (script or {}).items()}
        self.calls: list[tuple[Task, str]] = []

    def add(self, task: Task, *replies: str) -> None:
        self._script.setdefault(task, []).extend(replies)

    async def generate(self, task: Task, prompt: str) -> str:
        self.calls.append((task, prompt))
        queue = self._script.get(task)
        if not queue:
            raise LookupError(f"FakeLLM has no scripted reply for {task!r}.")
        return queue.pop(0)


def get_llm(settings: Settings) -> LLMClient:
    if settings.llm_mode == "fake":
        return FakeLLM()
    raise NotImplementedError("LLM_MODE=real arrives in Block 2 with the Gemini client.")
