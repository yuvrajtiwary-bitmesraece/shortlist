# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Who pays for AI calls, and counting them (spec 3.12, 8).

- A user with their own Gemini key (status ok): everything they ask for uses it, and
  no trial is used. Their calls are counted under their user id (for the admin page);
  Shortlist's budget doesn't apply.
- A saved key that stopped working: runs and answers stop with "add it again"; there's
  no silent switch to Shortlist's key (except for admins, who are on it anyway).
- Everyone else: Shortlist's key ("app"), counted per Pacific day in llm_usage_daily,
  inside APP_DAILY_LLM_BUDGET and APP_DAILY_EMBED_BUDGET. Admins (ADMIN_EMAILS) pay as
  "owner": no trial limit, still inside the budget.

Web reads the same table and shows the same answer before the click
(web/shortlist/runs/trials.py).

The key is decrypted only here, only to build the client for this request. It's never
logged, never returned and never put in a prompt.
"""

import logging
import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from . import crypto, sql
from .db import Database
from .embed.embedder import BATCH_SIZE, Embedder, GeminiEmbedder, Kind
from .llm import GeminiLLM, Generation, LLMClient, LLMError, LLMKeyInvalid, LLMRateLimited, Task
from .settings import Settings

logger = logging.getLogger(__name__)

PACIFIC = ZoneInfo("America/Los_Angeles")  # Gemini's daily quotas reset at its midnight
IST = ZoneInfo("Asia/Kolkata")

APP = "app"  # llm_usage_daily.key_owner for Shortlist's own key

# Enough left for one whole run (spec 3.12: about 10 calls; the run's search queries).
RUN_CALLS = 10
RUN_EMBEDS = 2

OWNER, OWN_KEY, TRIAL = "owner", "own_key", "trial"

KEY_INVALID = "Your Gemini key stopped working. Add it again (2 minutes) to keep going."
BUSY = "Busy, try again in a minute."


def pacific_today(now: datetime) -> date:
    return now.astimezone(PACIFIC).date()


def reset_at(now: datetime) -> datetime:
    """The next midnight in America/Los_Angeles (DST handled by zoneinfo)."""
    return datetime.combine(pacific_today(now) + timedelta(days=1), time(0), tzinfo=PACIFIC)


def reset_label(now: datetime) -> str:
    """ "1:30 pm IST" in winter, "12:30 pm IST" during US daylight time; "tomorrow" when
    that's after midnight in India."""
    at = reset_at(now).astimezone(IST)
    hour = at.hour % 12 or 12
    text = f"{hour}:{at:%M} {'am' if at.hour < 12 else 'pm'} IST"
    if at.date() != now.astimezone(IST).date():
        text += " tomorrow"
    return text


def no_trials(total: int) -> str:
    runs = "run" if total == 1 else "runs"
    return (
        f"You've used your {total} free {runs}. Add your free Gemini key (2 minutes) to keep going."
    )


def budget_used(reset: str) -> str:
    return (
        "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again "
        f"after {reset}."
    )


def daily_limit(reset: str) -> str:
    return f"Your free daily limit is used; it resets at {reset}."


# A per-minute limit on the user's own key: it passes in a minute, so no reset time.
KEY_BUSY = "Your Gemini key hit Google's per-minute limit. Try again in a minute."


class Refused(Exception):
    """This request can't use AI right now. `message` is shown to the user."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class Account:
    is_staff: bool
    trials_left: int
    key_ciphertext: str | None
    key_status: str | None

    @property
    def has_key(self) -> bool:
        return self.key_ciphertext is not None


@dataclass(frozen=True)
class Payer:
    billing: str  # own_key | owner | trial
    key_owner: str  # "app", or the user's id
    llm: LLMClient  # metered
    embedder: Embedder  # metered


async def account(db: Database, user_id: UUID, job_id: UUID) -> Account | None:
    """None if the job isn't in the user's inbox."""
    async with db.connection() as conn:
        cursor = await conn.execute(sql.USER_ACCESS, {"user_id": user_id, "job_id": job_id})
        row = await cursor.fetchone()
    if row is None:
        return None
    return Account(
        is_staff=bool(row["is_staff"]),
        trials_left=max(0, int(row["trial_runs_left"] or 0)),
        key_ciphertext=row["key_ciphertext"],
        key_status=row["key_status"],
    )


async def app_left(db: Database, settings: Settings, now: datetime) -> tuple[int, int]:
    """(LLM calls, embedding requests) left on Shortlist's key today."""
    async with db.connection() as conn:
        cursor = await conn.execute(sql.APP_USAGE_TODAY, {"day": pacific_today(now)})
        row = await cursor.fetchone()
    llm = int(row["llm"]) if row else 0
    embed = int(row["embed"]) if row else 0
    return (
        max(0, settings.app_daily_llm_budget - llm),
        max(0, settings.app_daily_embed_budget - embed),
    )


async def record(
    db: Database,
    key_owner: str,
    model: str,
    now: datetime,
    *,
    requests: int = 1,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Count calls that reached Google. A failure to count is logged, never raised: the
    user's answer matters more than the counter (the budget keeps ~20% headroom)."""
    try:
        async with db.connection() as conn:
            await conn.execute(
                sql.ADD_LLM_USAGE,
                {
                    "day": pacific_today(now),
                    "key_owner": key_owner[:40],
                    "model": model[:100],
                    "requests": requests,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
            )
    except Exception:
        logger.exception("couldn't record usage key_owner=%s model=%s", key_owner, model)


class MeteredLLM:
    """Counts each successful call in llm_usage_daily."""

    def __init__(self, inner: LLMClient, db: Database | None, key_owner: str) -> None:
        self._inner = inner
        self._db = db
        self.key_owner = key_owner

    async def structured[M: BaseModel](
        self, task: Task, schema: type[M], system: str, user: str, *, max_output_tokens: int
    ) -> Generation[M]:
        generation = await self._inner.structured(
            task, schema, system, user, max_output_tokens=max_output_tokens
        )
        if self._db is not None:
            await record(
                self._db,
                self.key_owner,
                generation.model,
                datetime.now(PACIFIC),
                input_tokens=generation.input_tokens,
                output_tokens=generation.output_tokens,
            )
        return generation


class MeteredEmbedder:
    """Counts each embedding request (one per batch of up to BATCH_SIZE texts)."""

    def __init__(self, inner: Embedder, db: Database | None, key_owner: str) -> None:
        self._inner = inner
        self._db = db
        self.key_owner = key_owner
        self.model = inner.model

    async def embed(self, texts: list[str], kind: Kind) -> list[list[float]]:
        vectors = await self._inner.embed(texts, kind)
        if self._db is not None and texts:
            requests = math.ceil(len(texts) / BATCH_SIZE)
            await record(
                self._db, self.key_owner, self.model, datetime.now(PACIFIC), requests=requests
            )
        return vectors


def app_payer(db: Database | None, billing: str, llm: LLMClient, embedder: Embedder) -> Payer:
    return Payer(billing, APP, MeteredLLM(llm, db, APP), MeteredEmbedder(embedder, db, APP))


# Clients on users' own keys, kept across requests: building them costs CPU, and kept
# ones reuse their TLS connections to Google. Keyed by the key itself (exact, so two
# users never share one), which these clients hold in memory anyway; the oldest goes
# when there are more than OWN_CLIENTS_KEPT.
OWN_CLIENTS_KEPT = 32
_own_clients: OrderedDict[str, tuple[Settings, GeminiLLM, GeminiEmbedder]] = OrderedDict()


def _clients_for(settings: Settings, key: str) -> tuple[GeminiLLM, GeminiEmbedder]:
    kept = _own_clients.get(key)
    if kept is not None and kept[0] is settings:
        _own_clients.move_to_end(key)
        return kept[1], kept[2]
    llm, embedder = GeminiLLM(settings, key), GeminiEmbedder(settings, key)
    _own_clients[key] = (settings, llm, embedder)
    _own_clients.move_to_end(key)
    while len(_own_clients) > OWN_CLIENTS_KEPT:
        _own_clients.popitem(last=False)
    return llm, embedder


def own_payer(
    db: Database | None,
    settings: Settings,
    user_id: UUID,
    key: str,
    app_llm: LLMClient,
    app_embedder: Embedder,
) -> Payer:
    """Clients on the user's own key. In fake mode (tests, CI, local without a key)
    the app's fakes stand in, so no request ever leaves the machine."""
    llm: LLMClient
    embedder: Embedder
    if settings.llm_mode == "fake":
        llm, embedder = app_llm, app_embedder
    else:
        llm, embedder = _clients_for(settings, key)
    owner = str(user_id)
    return Payer(OWN_KEY, owner, MeteredLLM(llm, db, owner), MeteredEmbedder(embedder, db, owner))


def own_key(settings: Settings, found: Account) -> str | None:
    """The user's key, decrypted, if it's saved and still works."""
    if found.key_ciphertext is None or found.key_status != "ok":
        return None
    key = crypto.decrypt(settings, found.key_ciphertext)
    if not key:
        # FIELD_ENCRYPTION_KEYS changed without the old key kept: saving it again fixes it.
        logger.warning("a saved Gemini key couldn't be decrypted")
        return None
    return key


async def saved_payer(
    db: Database | None,
    settings: Settings,
    user_id: UUID | None,
    app_llm: LLMClient,
    app_embedder: Embedder,
) -> Payer | None:
    """The user's own key for calls that aren't about one job (reading their resume,
    embedding and searching their evidence), if they saved one that works. None: these
    run on Shortlist's key, as they did before anyone could have a key (delta 2026-12-08)."""
    if db is None or user_id is None:
        return None
    async with db.connection() as conn:
        cursor = await conn.execute(sql.USER_GEMINI_KEY, {"user_id": user_id})
        row = await cursor.fetchone()
    if row is None:
        return None
    found = Account(
        is_staff=False,
        trials_left=0,
        key_ciphertext=row["key_ciphertext"],
        key_status=row["key_status"],
    )
    key = own_key(settings, found)
    if key is None:
        return None
    await touch_key(db, user_id)
    return own_payer(db, settings, user_id, key, app_llm, app_embedder)


def covered(exc: LLMError) -> bool:
    """An own-key failure Shortlist's key steps in for, on those calls: Google refused
    the key. The key is then marked, so web's caps apply to the user again. A key at
    its limit isn't covered: web doesn't count these calls for users with a key, so a
    key made with no quota would otherwise read resumes on Shortlist's key without end.
    (Overload isn't the key's fault either.)"""
    return isinstance(exc, LLMKeyInvalid)


async def own_first[T](
    db: Database | None,
    user_id: UUID | None,
    own: Payer | None,
    run: Callable[[Payer | None], Awaitable[T]],
) -> T:
    """`run` on the user's own key, then on Shortlist's (`run(None)`) if Google refused
    the key (it's marked, so web asks for it again). Other failures are raised with the
    own-key message, if there is one ("your key's daily limit resets at …")."""
    if own is not None and db is not None and user_id is not None:
        try:
            return await run(own)
        except LLMError as exc:
            message = await on_failure(db, user_id, own.billing, exc)
            if not covered(exc):
                if message:
                    exc.message = message
                raise
            logger.info("own key failed (%s): Shortlist's key steps in", type(exc).__name__)
    return await run(None)


async def choose(
    db: Database,
    settings: Settings,
    user_id: UUID,
    found: Account,
    app_llm: LLMClient,
    app_embedder: Embedder,
    *,
    calls: int,
    embeds: int = 0,
    now: datetime | None = None,
) -> Payer:
    """Own key if saved; otherwise Shortlist's key if today's budget has room for
    `calls` LLM calls and `embeds` embedding requests. Raises Refused."""
    if found.has_key:
        key = own_key(settings, found)
        if key is not None:
            await touch_key(db, user_id)
            return own_payer(db, settings, user_id, key, app_llm, app_embedder)
        if not found.is_staff:
            raise Refused(403, KEY_INVALID)
    moment = now or datetime.now(PACIFIC)
    llm_left, embed_left = await app_left(db, settings, moment)
    if llm_left < calls or embed_left < embeds:
        raise Refused(429, budget_used(reset_label(moment)))
    return app_payer(db, OWNER if found.is_staff else TRIAL, app_llm, app_embedder)


async def mark_key(db: Database, user_id: UUID, status: str) -> None:
    """Google refused the key: web shows "add it again" and stops using it."""
    async with db.connection() as conn:
        await conn.execute(sql.MARK_GEMINI_KEY, {"user_id": user_id, "status": status})


async def touch_key(db: Database, user_id: UUID) -> None:
    async with db.connection() as conn:
        await conn.execute(sql.TOUCH_GEMINI_KEY, {"user_id": user_id})


def own_key_message(billing: str, exc: LLMError, now: datetime) -> str | None:
    """A plain message for an own-key failure, or None to use the generic one."""
    if billing != OWN_KEY:
        return None
    if isinstance(exc, LLMKeyInvalid):
        return KEY_INVALID
    if isinstance(exc, LLMRateLimited):
        return daily_limit(reset_label(now)) if exc.daily else KEY_BUSY
    return None


async def for_request(
    db: Database,
    settings: Settings,
    user_id: UUID,
    job_id: UUID,
    app_llm: LLMClient,
    app_embedder: Embedder,
    *,
    calls: int,
    embeds: int = 0,
) -> Payer:
    """Who pays for one request about a job (parsing, answers, follow-ups). Raises
    Refused: 404 if the job isn't the user's."""
    found = await account(db, user_id, job_id)
    if found is None:
        raise Refused(404, "We couldn't find that job.")
    return await choose(
        db, settings, user_id, found, app_llm, app_embedder, calls=calls, embeds=embeds
    )


async def on_failure(db: Database, user_id: UUID, billing: str, exc: LLMError) -> str | None:
    """After an own-key failure: the message to show (None: the generic one). A key
    Google refused is marked invalid, so web asks for it again."""
    message = own_key_message(billing, exc, datetime.now(PACIFIC))
    if message and isinstance(exc, LLMKeyInvalid):
        try:
            await mark_key(db, user_id, "invalid")
        except Exception:
            logger.exception("couldn't mark a Gemini key invalid")
    return message
