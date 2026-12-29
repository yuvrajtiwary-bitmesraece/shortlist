# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Model routing and LLM clients (spec 3.6, 3.17, 8).

Every LLM call in Shortlist goes through `LLMClient.structured()`: it returns a
validated pydantic object, never free text. Rate limits follow spec 8: wait out a
short retry delay once, then switch to the fallback model, then fail with a plain
message. (The Gemini SDK's own retries ignore the server's retry delay, so they're
turned off and this module does the retrying.)
"""

import asyncio
import json
import logging
import re
import time
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib.resources import files
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from .settings import Settings

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

logger = logging.getLogger(__name__)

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

MAX_RETRY_WAIT_S = 10.0  # longer waits (daily quota) go straight to the fallback model
# Google answers "model is overloaded" (503) in bursts that usually pass in seconds:
# retry with pauses of 1, 2, 4, 8, 8 … seconds, alternating models, while the call's
# budget leaves room for another attempt.
TRANSIENT_WAIT_S = 1.0
MAX_TRANSIENT_WAIT_S = 8.0
MIN_ATTEMPT_S = 8.0
# A model that hangs may use this much of the budget while another is left to ask: a long
# draft takes less, and the next model gets a fair try with the rest.
HANG_SHARE = 2 / 3
_now = time.monotonic  # tests replace it with a clock their fake sleep moves on
_wall = time.time  # and this one, for "until Google's day ends"

PACIFIC = ZoneInfo("America/Los_Angeles")  # Gemini's daily quotas reset at its midnight

# (key tag, model) -> when Google's day ends (epoch seconds). A model whose daily quota
# ran out on a key isn't asked again on that key until then: each ask would be one more
# refused request and a few seconds of the user's wait. Per process, so a cold start
# asks once more; that's the only cost of forgetting.
_SPENT_FOR_DAY: dict[tuple[str, str], float] = {}


def spent_today(key: str, model: str) -> bool:
    until = _SPENT_FOR_DAY.get((key, model))
    if until is None:
        return False
    if _wall() >= until:
        _SPENT_FOR_DAY.pop((key, model), None)
        return False
    return True


def mark_spent(key: str, model: str) -> None:
    _SPENT_FOR_DAY[(key, model)] = next_pacific_midnight(_wall())


def next_pacific_midnight(now: float) -> float:
    today = datetime.fromtimestamp(now, PACIFIC).date()
    midnight = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=PACIFIC)
    return midnight.timestamp()


def key_tag(api_key: str) -> str:
    """Which key a remembered daily limit belongs to: its last 8 characters (about 2^48
    possibilities), kept in memory only and never logged. Not a hash: a fast hash of a
    secret is what code scanning flags, and nothing here needs one."""
    return api_key[-8:]


class Backoff:
    """Pauses between attempts after overloaded or timed-out answers, within a budget."""

    def __init__(self, budget_s: float) -> None:
        self.deadline = _now() + budget_s
        self._pause = TRANSIENT_WAIT_S

    def remaining(self) -> float:
        return self.deadline - _now()

    async def wait(self) -> bool:
        """Pause before the next attempt; False when the budget has no room for one."""
        if self.remaining() - self._pause < MIN_ATTEMPT_S:
            return False
        await asyncio.sleep(self._pause)
        self._pause = min(self._pause * 2, MAX_TRANSIENT_WAIT_S)
        return True

    async def wait_out(self, seconds: float | None) -> bool:
        """Wait as long as Google asked (a per-minute limit), if the budget has room for
        that and one more attempt. Unknown: a pause like any other."""
        if seconds is None:
            return await self.wait()
        pause = max(seconds, TRANSIENT_WAIT_S)
        if self.remaining() - pause < MIN_ATTEMPT_S:
            return False
        await asyncio.sleep(pause)
        return True


class ModelRouter:
    """Which model handles which task. The judge is deliberately a different model
    from the writer, so it doesn't share the writer's blind spots."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def model_for(self, task: Task) -> str:
        if task == "eval_judge":
            return self._settings.gemini_model_judge
        return self._settings.gemini_model_main

    def models_for(self, task: Task) -> list[str]:
        """In the order they're tried: the main model, the fallback, then the spares.
        The judge has no fallback."""
        if task == "eval_judge":
            return [self._settings.gemini_model_judge]
        chain = [
            self._settings.gemini_model_main,
            self._settings.gemini_model_fallback,
            *self._settings.gemini_models_spare,
        ]
        return list(dict.fromkeys(model for model in chain if model))


@dataclass(frozen=True)
class Generation[M: BaseModel]:
    value: M
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


class LLMError(Exception):
    """The model couldn't produce an answer. `message` is safe to show to users."""

    message = "Our AI couldn't finish this step. Please try again."

    def __init__(self, detail: str = "") -> None:
        super().__init__(detail or self.message)


class LLMRateLimited(LLMError):
    """`daily`: the main models' requests-per-day quota ran out (until Google's
    midnight); otherwise a per-minute limit, which passes in a minute or so."""

    message = "Our AI is busy right now. Please try again in a few minutes."

    def __init__(self, detail: str = "", *, daily: bool = False) -> None:
        super().__init__(detail)
        self.daily = daily


class LLMOverloaded(LLMError):
    """Google kept answering "overloaded" (503) or timing out for the whole budget."""

    message = (
        "Google's Gemini is overloaded right now and didn't answer, even after 40 seconds "
        "of retries. It isn't a quota problem. Please try again in a few minutes."
    )


class LLMKeyInvalid(LLMError):
    message = "The Gemini key was rejected. Check it on the keys page."


class LLMBadOutput(LLMError):
    message = "Our AI gave an answer we couldn't use. Please try again."


class RateLimitHit(Exception):
    def __init__(self, retry_after_s: float | None, *, daily: bool = False) -> None:
        super().__init__(f"rate limited, retry after {retry_after_s}, daily={daily}")
        self.retry_after_s = retry_after_s
        self.daily = daily  # the model's requests-per-day quota, not a per-minute one


class ModelDenied(Exception):
    """403 on one model. On the main or fallback model the key itself is refused (the
    API off in its project, a restriction, a suspension); on a spare it can just mean
    that model (a preview, say) isn't open to this key, which says nothing about the key."""


class TransientError(Exception):
    """A timeout, a 5xx or a dropped connection: worth one more try on the same model."""


def network_errors() -> tuple[type[BaseException], ...]:
    """What Google's SDK raises when the connection itself fails (refused, reset, cut
    off mid-answer): httpx's errors, or those of its own copy, httpx2. With our single
    attempt the SDK passes them on as they are; they aren't Google's answer, so they're
    tried again like a 5xx."""
    import httpx

    found: list[type[BaseException]] = [httpx.TransportError]
    try:
        import httpx2  # type: ignore[import-not-found,unused-ignore]

        found.append(httpx2.TransportError)
    except ImportError:
        pass
    return tuple(found)


class RequestRefused(Exception):
    """A 400 or 404 that isn't about the key: the same model would refuse it again, but
    the fallback model might not (a parameter one model doesn't support, say)."""


class LLMClient(Protocol):
    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]: ...


_RETRY_DELAY_PATTERNS = (
    re.compile(r"retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s"),
    re.compile(r"retry_delay\s*\{\s*seconds:\s*(\d+)"),
    re.compile(r"retry in (\d+(?:\.\d+)?)\s*s", re.IGNORECASE),
)


def retry_delay_seconds(exc: BaseException) -> float | None:
    """The server's suggested wait from a 429 (google.rpc.RetryInfo), if it sent one."""
    chain: list[BaseException] = [exc]
    if exc.__cause__ is not None:
        chain.append(exc.__cause__)
    for error in chain:
        details = getattr(error, "details", None)
        if isinstance(details, dict):
            for item in details.get("error", {}).get("details", []) or []:
                delay = item.get("retryDelay") if isinstance(item, dict) else None
                if isinstance(delay, str) and delay.endswith("s"):
                    try:
                        return float(delay[:-1])
                    except ValueError:
                        pass
    text = " ".join(str(e) for e in chain)
    for pattern in _RETRY_DELAY_PATTERNS:
        match = pattern.search(text)
        if match:
            return float(match.group(1))
    return None


def daily_quota_hit(exc: BaseException) -> bool:
    """A 429 for the model's requests-per-day quota (google.rpc.QuotaFailure names it,
    e.g. GenerateRequestsPerDayPerProjectPerModel-FreeTier), which no short wait fixes."""
    chain = [e for e in (exc, exc.__cause__) if e is not None]
    text = " ".join(f"{e} {getattr(e, 'details', '')}" for e in chain)
    return "PerDay" in text


def key_rejected(exc: BaseException) -> bool:
    """Google answers a revoked or mistyped key with 400 INVALID_ARGUMENT and reason
    API_KEY_INVALID (seen 2026-12-07; web/tests/fixtures/gemini), not with 401/403."""
    text = " ".join(str(e) for e in (exc, exc.__cause__) if e is not None)
    return "API_KEY_INVALID" in text or "API key not valid" in text


# Google names a suspended key in its message ("Consumer 'api_key:…'"): never log it.
KEY_TEXT = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|AQ\.[0-9A-Za-z_.\-]{20,}")


def google_reason(exc: BaseException) -> str:
    """Google's status and message for a refused request, for the logs: the field or
    feature Google objected to. Cut to 300 characters; prompts are masked anyway, and
    anything shaped like a key is blanked out."""
    cause = exc.__cause__ or exc
    status = getattr(cause, "status", None) or type(exc).__name__
    message = KEY_TEXT.sub("[key]", str(getattr(cause, "message", None) or cause))
    return f"{status}: {message[:300]}"


class RetryingLLM:
    """The retry and fallback policy, independent of any SDK. Subclasses implement
    `_call_once` and translate their SDK's errors into RateLimitHit / TransientError."""

    def __init__(self, router: ModelRouter, budget_s: float = 45.0, key: str = "") -> None:
        self._router = router
        self._budget_s = budget_s  # web waits 55 s for its synchronous calls
        self._key = key  # key_tag(): whose daily limits _SPENT_FOR_DAY remembers

    async def _call_once[M: BaseModel](
        self, model: str, schema: type[M], system: str, user: str, max_output_tokens: int
    ) -> Generation[M]:
        raise NotImplementedError

    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        """Each model has its own capacity and its own free limits, so:
        - overloaded or timed out: the next model; once every model has had a try, a
          pause (1, 2, 4, 8, 8 … s) and another round, until the budget runs out;
        - rate limited: wait out a short retry delay once per model, else drop that model;
        - refused, or an answer that doesn't fit the schema: drop that model.
        Only the main and fallback models' rate limits make the call "busy": a spare's
        small daily limit running out says nothing about the user's quota. A model whose
        daily quota ran out isn't asked again on this key until Google's day ends."""
        chain = self._router.models_for(task)
        primary = set(chain[:2])
        models = [m for m in chain if not spent_today(self._key, m)]
        backoff = Backoff(self._budget_s)
        waited: set[str] = set()
        rate_limited = any(m not in models for m in primary)
        daily = {m for m in primary if m not in models}  # main models out until midnight
        overloaded = bad_output = False
        turn = tried = attempts = 0
        while models:
            if attempts and backoff.remaining() < MIN_ATTEMPT_S:
                break  # no room left for another attempt
            attempts += 1
            model = models[turn % len(models)]
            room = backoff.remaining()
            if len(models) - tried > 1:  # someone else could still answer
                room = min(room, self._budget_s * HANG_SHARE)
            try:
                return await asyncio.wait_for(
                    self._call_once(model, schema, system, user, max_output_tokens),
                    timeout=max(room, MIN_ATTEMPT_S),
                )
            except RateLimitHit as hit:
                rate_limited = rate_limited or model in primary
                wait = hit.retry_after_s
                logger.info("llm rate limited task=%s model=%s retry_after=%s daily=%s",
                            task, model, wait, hit.daily)  # fmt: skip
                if hit.daily:
                    mark_spent(self._key, model)
                    if model in primary:
                        daily.add(model)
                    models.remove(model)
                    continue
                if (
                    model not in waited
                    and wait is not None
                    and wait <= min(MAX_RETRY_WAIT_S, backoff.remaining() - MIN_ATTEMPT_S)
                ):
                    waited.add(model)
                    await asyncio.sleep(wait)
                    continue
                models.remove(model)  # long or unknown wait: the next model
            except (TransientError, TimeoutError) as exc:
                overloaded = True
                reason = str(exc) or "no answer in time"
                logger.info("llm transient error task=%s model=%s: %s", task, model, reason)
                turn += 1
                tried += 1
                if tried >= len(models):  # every model has had a try since the last pause
                    tried = 0
                    if not await backoff.wait():
                        break
            except RequestRefused as exc:
                logger.warning("llm request refused task=%s model=%s %s", task, model, exc)
                models.remove(model)  # the same model would refuse again
            except ModelDenied as exc:
                if model in primary:
                    raise LLMKeyInvalid() from exc
                models.remove(model)  # a spare this key can't use; the key is fine
            except LLMBadOutput:
                bad_output = True
                models.remove(model)  # another model may answer in the schema
        if rate_limited:
            raise LLMRateLimited(daily=primary <= daily)
        if overloaded:
            logger.warning("llm gave up task=%s after %.0f s of overloaded answers", task,
                           self._budget_s - backoff.remaining())  # fmt: skip
            raise LLMOverloaded()
        if bad_output:
            raise LLMBadOutput()
        raise LLMError()


def _drop_nul(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_drop_nul(v) for v in value]
    if isinstance(value, dict):
        return {k: _drop_nul(v) for k, v in value.items()}
    return value


def without_nul[M: BaseModel](answer: M) -> M:
    """The model's answer without NUL characters: valid in JSON and in the schema, but
    Postgres refuses the whole row for one."""
    data = answer.model_dump()
    cleaned = _drop_nul(data)
    return answer if cleaned == data else type(answer).model_validate(cleaned)


class GeminiLLM(RetryingLLM):
    """Gemini through langchain-google-genai, with structured (JSON schema) output."""

    def __init__(self, settings: Settings, api_key: str) -> None:
        super().__init__(
            ModelRouter(settings), budget_s=settings.llm_retry_budget_s, key=key_tag(api_key)
        )
        self._api_key = api_key
        self._timeout_s = settings.llm_call_timeout_s
        # Chat clients by (model, max tokens), per event loop: a client keeps its HTTP
        # connections open, so the next call skips the TLS handshake, but those
        # connections belong to the loop that opened them.
        self._chats: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, dict[tuple[str, int], BaseChatModel]
        ] = weakref.WeakKeyDictionary()

    def _chat(self, model: str, max_output_tokens: int) -> "BaseChatModel":
        chats = self._chats.setdefault(asyncio.get_running_loop(), {})
        chat = chats.get((model, max_output_tokens))
        if chat is None:
            chat = chats[(model, max_output_tokens)] = self._new_chat(model, max_output_tokens)
        return chat

    def _new_chat(self, model: str, max_output_tokens: int) -> "BaseChatModel":
        from langchain_google_genai import ChatGoogleGenerativeAI  # heavy: import lazily

        kwargs: dict[str, Any] = {}
        if model.startswith("gemini-"):
            # Lowest level on Flash-Lite (docs, 2026-12-06): extraction needs no reasoning.
            kwargs["thinking_level"] = "minimal"
        return ChatGoogleGenerativeAI(
            model=model,
            api_key=self._api_key,
            temperature=0,
            max_output_tokens=max_output_tokens,
            timeout=self._timeout_s,
            max_retries=1,  # 1 = no SDK retries; RetryingLLM honours the retry delay
            **kwargs,
        )

    async def _call_once[M: BaseModel](
        self, model: str, schema: type[M], system: str, user: str, max_output_tokens: int
    ) -> Generation[M]:
        from langchain_google_genai.chat_models import (
            ChatGoogleGenerativeAIError,
            GoogleAPIError,
            GoogleAuthenticationError,
            GooglePermissionDeniedError,
            GoogleRateLimitError,
        )

        dropped = network_errors()
        runnable = self._chat(model, max_output_tokens).with_structured_output(
            schema, method="json_schema", include_raw=True
        )
        try:
            out = await runnable.ainvoke([("system", system), ("human", user)])
        except GoogleRateLimitError as exc:
            raise RateLimitHit(retry_delay_seconds(exc), daily=daily_quota_hit(exc)) from exc
        except GoogleAuthenticationError as exc:  # 401: Google doesn't know the key
            logger.warning("llm key refused model=%s %s", model, google_reason(exc))
            raise LLMKeyInvalid() from exc
        except GooglePermissionDeniedError as exc:
            # 403: a key Google knows but won't serve, at least not this model. The
            # reason says which; RetryingLLM decides what it means for the key.
            logger.warning("llm key refused model=%s %s", model, google_reason(exc))
            raise ModelDenied(google_reason(exc)) from exc
        except (GoogleAPIError, TimeoutError) as exc:
            if key_rejected(exc):
                logger.warning("llm key refused model=%s %s", model, google_reason(exc))
                raise LLMKeyInvalid() from exc
            raise TransientError(google_reason(exc)) from exc
        except ChatGoogleGenerativeAIError as exc:
            # Every other client error: 400 (GoogleInvalidRequestError, which is also how
            # Google answers a bad key), 404 and the rest. langchain-google-genai 4.5
            # raises these instead of GoogleAPIError, which is 5xx only.
            if key_rejected(exc):
                logger.warning("llm key refused model=%s %s", model, google_reason(exc))
                raise LLMKeyInvalid() from exc
            raise RequestRefused(google_reason(exc)) from exc
        except dropped as exc:
            raise TransientError(f"connection: {type(exc).__name__}") from exc
        parsed = out.get("parsed") if isinstance(out, dict) else None
        if not isinstance(out, dict) or not isinstance(parsed, schema):
            raw = out.get("raw") if isinstance(out, dict) else None
            meta = getattr(raw, "response_metadata", None) or {}
            logger.warning("llm output failed validation model=%s finish_reason=%s max_tokens=%s",
                           model, meta.get("finish_reason"), max_output_tokens)  # fmt: skip
            raise LLMBadOutput()
        usage = getattr(out.get("raw"), "usage_metadata", None) or {}
        return Generation(
            value=without_nul(parsed),
            model=model,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
        )


class FakeLLM:
    """Scripted replies, in order, per task (LLM_MODE=fake, tests and CI). Asking for a
    reply that wasn't scripted is an error, so a missing fixture can never quietly make
    a test pass. Replies are dicts (validated against the schema) or exceptions.

    `defaults` answer a task whenever its script is empty. Only the app's own fake mode
    (local development without a key, the CI smoke test) uses them; tests don't."""

    def __init__(
        self,
        script: dict[Task, list[Any]] | None = None,
        defaults: dict[Task, Any] | None = None,
    ) -> None:
        self._script: dict[Task, list[Any]] = {k: list(v) for k, v in (script or {}).items()}
        self._defaults: dict[Task, Any] = dict(defaults or {})
        self.calls: list[tuple[Task, str, str]] = []

    def add(self, task: Task, *replies: Any) -> None:
        self._script.setdefault(task, []).extend(replies)

    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        self.calls.append((task, system, user))
        queue = self._script.get(task)
        if queue:
            reply = queue.pop(0)
        elif task in self._defaults:
            reply = self._defaults[task]
        else:
            raise LookupError(f"FakeLLM has no scripted reply for {task!r}.")
        if isinstance(reply, BaseException):
            raise reply
        return Generation(value=schema.model_validate(reply), model="fake")


def fake_defaults() -> dict[Task, Any]:
    """Synthetic replies (a fictional person) for LLM_MODE=fake."""
    folder = files("shortlist_ai") / "fake_replies"
    return {
        cast("Task", item.name.removesuffix(".json")): json.loads(item.read_text("utf-8"))
        for item in folder.iterdir()
        if item.name.endswith(".json")
    }


def get_llm(settings: Settings) -> LLMClient:
    """The app's own client (trial and owner runs). quota.py builds own-key clients."""
    if settings.llm_mode == "fake":
        return FakeLLM(defaults=fake_defaults())
    if settings.gemini_api_key is None:
        raise RuntimeError("LLM_MODE=real needs GEMINI_API_KEY.")
    return GeminiLLM(settings, settings.gemini_api_key.get_secret_value())
