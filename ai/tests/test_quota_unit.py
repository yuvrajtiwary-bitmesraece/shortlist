# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Who pays for AI calls (spec 3.12): the reset time in both US seasons, metering, the
choice between the user's key and Shortlist's budget, settling trials, and Google's
answer to a key it doesn't accept. The database parts run in test_runs_db.py."""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel

from shortlist_ai import quota, sql
from shortlist_ai.db import Database
from shortlist_ai.embed.embedder import BATCH_SIZE, FakeEmbedder, GeminiEmbedder
from shortlist_ai.llm import (
    FakeLLM,
    GeminiLLM,
    LLMError,
    LLMKeyInvalid,
    LLMOverloaded,
    LLMRateLimited,
    key_rejected,
)
from shortlist_ai.runs.runner import settle_for
from shortlist_ai.settings import Settings

from .conftest import SECRET

FIXTURES = Path(__file__).parent / "fixtures" / "gemini"
USER = uuid.UUID("0193a0b4-7a51-7cc0-8000-000000000001")


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "label"),
    [
        # Winter (PST, UTC-8): midnight Pacific is 1:30 pm in India.
        (utc(2026, 12, 7, 4, 30), "1:30 pm IST"),
        # US daylight time (PDT, UTC-7): 12:30 pm.
        (utc(2026, 7, 1, 4, 30), "12:30 pm IST"),
        # After today's reset in India, the next one is tomorrow.
        (utc(2026, 12, 7, 9, 30), "1:30 pm IST tomorrow"),
        # The day the US clocks go forward (8 March 2026): the next reset is on PDT.
        (utc(2026, 3, 8, 10, 0), "12:30 pm IST tomorrow"),
        # The day they go back (1 November 2026): the next reset is on PST.
        (utc(2026, 11, 1, 12, 0), "1:30 pm IST tomorrow"),
    ],
)
def test_the_reset_time_is_midnight_pacific_shown_in_india(now: datetime, label: str) -> None:
    assert quota.reset_label(now) == label


def test_the_pacific_day_is_the_quota_day() -> None:
    # 7 Dec, 10:00 IST is still 6 Dec in California.
    assert str(quota.pacific_today(utc(2026, 12, 7, 4, 30))) == "2026-12-06"


def test_the_messages_say_what_to_do() -> None:
    assert quota.no_trials(2) == (
        "You've used your 2 free runs. Add your free Gemini key (2 minutes) to keep going."
    )
    assert quota.no_trials(1).startswith("You've used your 1 free run.")
    assert quota.budget_used("1:30 pm IST") == (
        "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again "
        "after 1:30 pm IST."
    )
    assert quota.daily_limit("12:30 pm IST") == (
        "Your free daily limit is used; it resets at 12:30 pm IST."
    )


class RecordingDB:
    """Stands in for Database: records each statement and its parameters."""

    def __init__(self, fail: bool = False) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    @asynccontextmanager
    async def connection(self) -> AsyncIterator["RecordingDB"]:
        yield self

    async def execute(self, statement: str, params: dict[str, Any] | None = None) -> Any:
        if self.fail:
            raise RuntimeError("database down")
        self.executed.append((statement, params or {}))
        return self

    async def fetchone(self) -> None:
        return None


class Reply(BaseModel):
    text: str


async def test_each_successful_call_is_counted_with_its_model_and_tokens() -> None:
    db = RecordingDB()
    llm = quota.MeteredLLM(FakeLLM({"fit_check": [{"text": "ok"}]}), cast(Database, db), "app")
    generation = await llm.structured("fit_check", Reply, "s", "u", max_output_tokens=10)
    assert generation.value.text == "ok"
    ((statement, params),) = db.executed
    assert statement == sql.ADD_LLM_USAGE
    assert params["key_owner"] == "app" and params["model"] == "fake"
    assert params["requests"] == 1


async def test_a_failed_call_is_not_counted() -> None:
    db = RecordingDB()
    llm = quota.MeteredLLM(FakeLLM({"fit_check": [LLMError()]}), cast(Database, db), "app")
    with pytest.raises(LLMError):
        await llm.structured("fit_check", Reply, "s", "u", max_output_tokens=10)
    assert db.executed == []


async def test_a_counter_that_cant_be_written_doesnt_lose_the_answer() -> None:
    db = RecordingDB(fail=True)
    llm = quota.MeteredLLM(FakeLLM({"fit_check": [{"text": "ok"}]}), cast(Database, db), "app")
    generation = await llm.structured("fit_check", Reply, "s", "u", max_output_tokens=10)
    assert generation.value.text == "ok"


async def test_embeddings_count_one_request_per_batch() -> None:
    db = RecordingDB()
    embedder = quota.MeteredEmbedder(FakeEmbedder(), cast(Database, db), str(USER))
    vectors = await embedder.embed([f"t{i}" for i in range(BATCH_SIZE * 2 + 1)], "document")
    assert len(vectors) == BATCH_SIZE * 2 + 1
    ((_, params),) = db.executed
    assert params["requests"] == 3 and params["model"] == "fake-embedding"
    assert params["key_owner"] == str(USER)
    assert "embedding" in embedder.model  # how the budget tells embeddings apart


def account(**overrides: Any) -> quota.Account:
    values: dict[str, Any] = {
        "is_staff": False,
        "trials_left": 2,
        "key_ciphertext": None,
        "key_status": None,
    }
    return quota.Account(**{**values, **overrides})


@pytest.fixture
def left(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Shortlist's key today, and calls to the key's database helpers."""
    world: dict[str, Any] = {"left": (400, 800), "touched": 0}

    async def app_left(*_args: Any) -> tuple[int, int]:
        return world["left"]

    async def touch_key(*_args: Any) -> None:
        world["touched"] += 1

    monkeypatch.setattr(quota, "app_left", app_left)
    monkeypatch.setattr(quota, "touch_key", touch_key)
    monkeypatch.setattr(quota.crypto, "decrypt", lambda _s, token: "AIzaKey" if token else "")
    return world


async def choose(settings: Settings, found: quota.Account, **kwargs: Any) -> quota.Payer:
    kwargs.setdefault("calls", quota.RUN_CALLS)
    return await quota.choose(
        cast(Database, RecordingDB()), settings, USER, found, FakeLLM(), FakeEmbedder(), **kwargs
    )


async def test_a_working_key_pays_for_everything(settings: Settings, left: dict[str, Any]) -> None:
    left["left"] = (0, 0)  # Shortlist's budget doesn't matter
    payer = await choose(settings, account(key_ciphertext="token", key_status="ok"))
    assert payer.billing == quota.OWN_KEY and payer.key_owner == str(USER)
    assert left["touched"] == 1


def test_real_mode_builds_clients_on_the_users_key(settings: Settings) -> None:
    real = settings.model_copy(update={"llm_mode": "real"})
    payer = quota.own_payer(None, real, USER, "AIzaKey", FakeLLM(), FakeEmbedder())
    assert isinstance(cast(Any, payer.llm)._inner, GeminiLLM)
    assert isinstance(cast(Any, payer.embedder)._inner, GeminiEmbedder)


def test_a_users_clients_are_kept_and_never_shared(settings: Settings) -> None:
    real = settings.model_copy(update={"llm_mode": "real"})

    def clients(key: str, user: uuid.UUID = USER) -> tuple[Any, Any]:
        payer = quota.own_payer(None, real, user, key, FakeLLM(), FakeEmbedder())
        return cast(Any, payer.llm)._inner, cast(Any, payer.embedder)._inner

    first = clients("AIzaKeyOne")
    assert clients("AIzaKeyOne") == first  # the next request reuses them
    other = clients("AIzaKeyTwo", uuid.uuid4())
    assert other[0] is not first[0] and other[1] is not first[1]
    assert other[0]._api_key == "AIzaKeyTwo"
    for i in range(quota.OWN_CLIENTS_KEPT):
        clients(f"AIzaKey{i:03}")
    assert clients("AIzaKeyOne")[0] is not first[0]  # the oldest went


@pytest.mark.parametrize(
    "found",
    [
        account(key_ciphertext="token", key_status="invalid"),
        account(key_ciphertext="token", key_status="quota_exhausted"),
        account(key_ciphertext="", key_status="ok"),  # can't be decrypted any more
    ],
)
async def test_a_saved_key_that_doesnt_work_stops_it(
    settings: Settings, left: dict[str, Any], found: quota.Account
) -> None:
    with pytest.raises(quota.Refused) as refused:
        await choose(settings, found)
    assert (refused.value.status_code, refused.value.message) == (403, quota.KEY_INVALID)


@pytest.mark.parametrize(
    ("found", "billing"),
    [
        (account(), "trial"),
        (account(is_staff=True), "owner"),
        # An admin whose key stopped working is on Shortlist's key anyway (as on web).
        (account(is_staff=True, key_ciphertext="token", key_status="invalid"), "owner"),
    ],
)
async def test_without_a_working_key_shortlists_key_pays(
    settings: Settings, left: dict[str, Any], found: quota.Account, billing: str
) -> None:
    payer = await choose(settings, found)
    assert payer.billing == billing and payer.key_owner == quota.APP


@pytest.mark.parametrize(
    ("remaining", "calls", "embeds", "ok"),
    [
        ((10, 2), quota.RUN_CALLS, quota.RUN_EMBEDS, True),
        ((9, 800), quota.RUN_CALLS, quota.RUN_EMBEDS, False),  # less than one run
        ((400, 1), quota.RUN_CALLS, quota.RUN_EMBEDS, False),
        ((1, 0), 1, 0, True),  # one answer needs one call
        ((0, 800), 1, 0, False),
    ],
)
async def test_the_budget_needs_room_for_the_whole_request(
    settings: Settings,
    left: dict[str, Any],
    remaining: tuple[int, int],
    calls: int,
    embeds: int,
    ok: bool,
) -> None:
    left["left"] = remaining
    found = account(is_staff=True)  # admins are inside the budget too
    if ok:
        await choose(settings, found, calls=calls, embeds=embeds)
        return
    with pytest.raises(quota.Refused) as refused:
        await choose(settings, found, calls=calls, embeds=embeds, now=utc(2026, 12, 7, 4, 30))
    assert refused.value.status_code == 429
    assert refused.value.message == quota.budget_used("1:30 pm IST")


@pytest.mark.parametrize(
    ("status", "kind", "settle"),
    [
        ("awaiting_input", "knockout_confirm", "keep"),  # held while the question waits
        ("awaiting_input", "review", "consume"),  # the expensive work is done
        ("completed", None, "consume"),
        ("failed", None, "refund"),
        ("cancelled", None, "refund"),  # the user stopped at the deal-breaker
    ],
)
def test_when_a_trial_is_consumed_or_refunded(status: str, kind: str | None, settle: str) -> None:
    assert settle_for(status, kind) == settle


@pytest.mark.parametrize(
    ("status", "code", "settle"),
    [
        ("cancelled", "", "consume"),  # "no" at the deal-breaker, after the fit report
        ("failed", "run", "consume"),  # the user's data: no resume lines to draft from
        ("failed", "LLMOverloaded", "refund"),  # Google's failure, not the user's
        ("failed", "timeout", "refund"),
        ("failed", "error", "refund"),  # ours
    ],
)
def test_after_the_fit_report_only_failures_outside_the_users_hands_refund(
    status: str, code: str, settle: str
) -> None:
    assert settle_for(status, None, fit_reported=True, error_code=code) == settle


def test_own_key_failures_get_their_own_words() -> None:
    now = utc(2026, 12, 7, 4, 30)
    assert quota.own_key_message("own_key", LLMKeyInvalid(), now) == quota.KEY_INVALID
    assert quota.own_key_message("own_key", LLMRateLimited(daily=True), now) == quota.daily_limit(
        "1:30 pm IST"
    )
    # A per-minute limit passes in a minute: no talk of a day's limit and its reset.
    assert quota.own_key_message("own_key", LLMRateLimited(), now) == quota.KEY_BUSY
    assert quota.own_key_message("own_key", LLMError(), now) is None
    assert quota.own_key_message("trial", LLMRateLimited(), now) is None  # Shortlist's limit


def test_googles_answer_to_a_bad_key_is_recognised() -> None:
    """Google answers a mistyped or revoked key with 400 API_KEY_INVALID (real reply)."""
    body = json.loads((FIXTURES / "error_400_key_invalid.json").read_text("utf-8"))
    wrapper = RuntimeError("request failed")
    wrapper.__cause__ = RuntimeError(json.dumps(body))
    assert key_rejected(wrapper)
    assert not key_rejected(RuntimeError("400 INVALID_ARGUMENT: bad schema"))


async def test_the_embedder_treats_a_bad_key_as_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    from google import genai
    from google.genai import errors

    body = json.loads((FIXTURES / "error_400_key_invalid.json").read_text("utf-8"))

    class Models:
        async def embed_content(self, **_kwargs: Any) -> Any:
            raise errors.ClientError(400, body)

    class Client:
        def __init__(self, **_kwargs: Any) -> None:
            class Aio:
                models = Models()

                async def aclose(self) -> None:
                    return None

            self.aio = Aio()

    monkeypatch.setattr(genai, "Client", Client)
    settings = Settings(_env_file=None, ai_jwt_secret=SECRET, gemini_api_key="k")
    with pytest.raises(LLMKeyInvalid):
        await GeminiEmbedder(settings, "bad").embed(["a"], "document")


# --- Reading a resume, embedding and searching evidence: the user's own key first
# (delta 2026-12-08) ---


class KeyRowDB(RecordingDB):
    """A database whose key lookup finds `row`."""

    def __init__(self, row: dict[str, Any] | None) -> None:
        super().__init__()
        self.row = row

    async def fetchone(self) -> Any:
        return self.row


async def test_a_saved_working_key_reads_the_resume(
    settings: Settings, left: dict[str, Any]
) -> None:
    db = KeyRowDB({"key_ciphertext": "token", "key_status": "ok"})
    payer = await quota.saved_payer(cast(Database, db), settings, USER, FakeLLM(), FakeEmbedder())
    assert payer is not None
    assert payer.billing == quota.OWN_KEY and payer.key_owner == str(USER)
    assert db.executed[0] == (sql.USER_GEMINI_KEY, {"user_id": USER})
    assert left["touched"] == 1


NO_KEY_ROWS = [
    None,
    {"key_ciphertext": "token", "key_status": "invalid"},
    {"key_ciphertext": None, "key_status": None},
]


@pytest.mark.parametrize("row", NO_KEY_ROWS)
async def test_without_a_working_key_shortlists_key_reads_it(
    settings: Settings, left: dict[str, Any], row: dict[str, Any] | None
) -> None:
    db = cast(Database, KeyRowDB(row))
    assert await quota.saved_payer(db, settings, USER, FakeLLM(), FakeEmbedder()) is None
    assert await quota.saved_payer(None, settings, USER, FakeLLM(), FakeEmbedder()) is None
    assert await quota.saved_payer(db, settings, None, FakeLLM(), FakeEmbedder()) is None
    assert left["touched"] == 0


async def test_shortlists_key_steps_in_when_the_users_key_is_refused(
    settings: Settings,
) -> None:
    db = RecordingDB()
    own = quota.own_payer(None, settings, USER, "AIzaKey", FakeLLM(), FakeEmbedder())
    tried: list[str] = []

    async def run(payer: quota.Payer | None) -> str:
        tried.append(payer.billing if payer else "app")
        if payer is not None:
            raise LLMKeyInvalid()
        return "read"

    assert await quota.own_first(cast(Database, db), USER, own, run) == "read"
    assert tried == [quota.OWN_KEY, "app"]
    marked = [p for s, p in db.executed if s == sql.MARK_GEMINI_KEY]
    assert marked == [{"user_id": USER, "status": "invalid"}]  # web's caps apply again


async def test_a_key_at_its_limit_says_so_instead_of_using_shortlists(
    settings: Settings,
) -> None:
    """Security audit, 2026-12-09: a key made with no quota passes the save check, and
    web doesn't cap uploads for users with a key, so falling back here would let one
    account read resumes on Shortlist's key without end."""
    db = RecordingDB()
    own = quota.own_payer(None, settings, USER, "AIzaKey", FakeLLM(), FakeEmbedder())
    tried: list[str] = []

    async def run(payer: quota.Payer | None) -> str:
        tried.append(payer.billing if payer else "app")
        raise LLMRateLimited(daily=True)

    with pytest.raises(LLMRateLimited) as caught:
        await quota.own_first(cast(Database, db), USER, own, run)
    assert tried == [quota.OWN_KEY]
    assert "daily" in caught.value.message.lower()
    assert [p for s, p in db.executed if s == sql.MARK_GEMINI_KEY] == []


async def test_an_overloaded_google_isnt_the_keys_fault(settings: Settings) -> None:
    own = quota.own_payer(None, settings, USER, "AIzaKey", FakeLLM(), FakeEmbedder())

    async def run(payer: quota.Payer | None) -> str:
        raise LLMOverloaded()

    with pytest.raises(LLMOverloaded):
        await quota.own_first(cast(Database, RecordingDB()), USER, own, run)


async def test_without_a_key_it_runs_once_on_shortlists(settings: Settings) -> None:
    tried: list[quota.Payer | None] = []

    async def run(payer: quota.Payer | None) -> str:
        tried.append(payer)
        return "read"

    assert await quota.own_first(None, None, None, run) == "read" and tried == [None]
