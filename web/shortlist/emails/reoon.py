"""Reoon Email Verifier client (delta 2026-12-08): asks a company's mail server whether
an address exists, without sending it anything.

Checked against Reoon's API docs (reoon.com/articles/api-documentation-of-reoon-email-verifier)
in December 2026:
- GET https://emailverifier.reoon.com/api/v1/verify?email=&key=&mode=power. Power mode
  talks to the mail server, so it takes a few seconds to more than a minute. Its
  statuses: safe, invalid, disabled, disposable, inbox_full, catch_all, role_account,
  spamtrap, unknown; `is_catch_all` says the server accepts every address.
- GET https://emailverifier.reoon.com/api/v1/check-account-balance/?key= gives
  `api_status` and the credits left today and one-time (`remaining_daily_credits`,
  `remaining_instant_credits`). It uses no credit.
- No more than 5 checks at once. The free plan gives 20 checks a day and 100 one-time
  credits, with no card.
- A wrong key gets HTTP 401 `{"status": "error", "reason": "Invalid API key."}` (tried
  with a made-up key). Other errors aren't documented: one that mentions credits is
  taken as used up.

The key travels in the query string, so no URL is logged (and httpx is kept at WARNING
in settings). Only Reoon's status word is logged, never the address.
"""

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from shortlist.common import outside

logger = logging.getLogger(__name__)

VERIFY_URL = "https://emailverifier.reoon.com/api/v1/verify"
BALANCE_URL = "https://emailverifier.reoon.com/api/v1/check-account-balance/"
# Power mode can take more than a minute when the mail server is slow.
TIMEOUT = httpx.Timeout(75.0, connect=5.0)
BALANCE_TIMEOUT = httpx.Timeout(10.0, connect=4.0)
AT_ONCE = 5  # Reoon's limit on checks running together

INVALID = "invalid"
OUT_OF_CREDITS = "out_of_credits"
BUSY = "busy"
UNAVAILABLE = "unavailable"

# What the mail server said (power mode)
SAFE = "safe"
NOT_THERE = frozenset({"invalid", "disabled"})
CATCH_ALL = "catch_all"
STATUSES = frozenset(
    {
        SAFE,
        "invalid",
        "disabled",
        "disposable",
        "inbox_full",
        CATCH_ALL,
        "role_account",
        "spamtrap",
        "unknown",
    }
)


class ReoonError(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class Verdict:
    status: str  # one of STATUSES
    catch_all: bool = False  # the server accepts every address, so it can't tell

    @property
    def exists(self) -> bool:
        return self.status == SAFE

    @property
    def missing(self) -> bool:
        return self.status in NOT_THERE


@dataclass(frozen=True)
class Balance:
    active: bool
    daily: int
    instant: int

    @property
    def left(self) -> int:
        return self.daily + self.instant


def _kind(status: int, data: Any) -> str:
    reason = str(data.get("reason") or "").lower() if isinstance(data, dict) else ""
    if status in (401, 403) or "api key" in reason:
        return INVALID
    if status == 402 or "credit" in reason or "balance" in reason:
        return OUT_OF_CREDITS
    if status == 429:
        return BUSY
    return UNAVAILABLE


def _get(url: str, params: dict[str, str], timeout: httpx.Timeout, what: str) -> dict[str, Any]:
    outside.guard("reoon")
    try:
        response = httpx.get(
            url, params=params, headers={"Accept": "application/json"}, timeout=timeout
        )
    except httpx.HTTPError as exc:
        logger.warning("reoon %s failed error=%s", what, type(exc).__name__)
        raise ReoonError(UNAVAILABLE) from exc
    try:
        data = response.json()
    except ValueError:
        data = None
    failed = response.status_code >= 400 or (
        isinstance(data, dict) and data.get("status") == "error"
    )
    if failed or not isinstance(data, dict):
        kind = _kind(response.status_code, data)
        logger.warning("reoon %s failed status=%s kind=%s", what, response.status_code, kind)
        raise ReoonError(kind)
    return data


def verify(key: str, email: str) -> Verdict:
    """Ask the address's mail server whether it exists (power mode: one credit)."""
    data = _get(VERIFY_URL, {"email": email, "key": key, "mode": "power"}, TIMEOUT, "verify")
    status = str(data.get("status") or "").lower()
    if status not in STATUSES:
        status = "unknown"
    catch_all = status == CATCH_ALL or data.get("is_catch_all") is True
    logger.info("reoon verify status=%s catch_all=%s", status, catch_all)
    return Verdict(status, catch_all)


def _count(value: Any) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def balance(key: str) -> Balance:
    """The key's credits left (today's and one-time). Uses no credit."""
    data = _get(BALANCE_URL, {"key": key}, BALANCE_TIMEOUT, "balance")
    return Balance(
        active=str(data.get("api_status") or "").lower() == "active",
        daily=_count(data.get("remaining_daily_credits")),
        instant=_count(data.get("remaining_instant_credits")),
    )
