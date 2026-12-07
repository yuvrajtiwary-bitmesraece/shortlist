"""Hunter client (spec 3.10): the free account check, Email Finder, Domain Search and
Email Verifier.

Checked against Hunter's API docs in December 2026 (docs/spec-deltas.md):
- The key goes in the X-API-KEY header, never in a URL.
- GET /account is free. `requests.credits` (one shared pool) or `requests.searches`
  says what's left; `remaining` is the number to use.
- Email Finder costs 1 credit, and only when it finds an email.
- Domain Search costs 1 credit per email it returns; a free account gets at most 10.
- Email Verifier costs half a credit. 202 means it's still checking and 222 that the
  mail server didn't answer; neither is charged.
- 401 is a bad key, 403 the rate limit and 429 the monthly usage limit: the reverse
  of PDL. 451 means the person asked Hunter not to share their email.

Nothing from Hunter is logged except status codes and error ids: never a name or an
address.
"""

import logging
import math
import time
from dataclasses import dataclass
from typing import Any

import httpx
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from shortlist.common import outside
from shortlist.ops import provider_errors

logger = logging.getLogger(__name__)

BASE_URL = "https://api.hunter.io/v2"
TIMEOUT = httpx.Timeout(8.0, connect=4.0)
RETRY_WAIT_S = 2.0
FREE_PLAN_RESULTS = 10  # Domain Search's limit + offset on a free account
MAX_EMAIL_CHARS = 254

INVALID = "invalid"
OUT_OF_CREDITS = "out_of_credits"
BUSY = "busy"
UNAVAILABLE = "unavailable"
CLAIMED = "claimed"
REJECTED = "rejected"

MESSAGES = {
    INVALID: "Hunter didn't accept your key. Add it again on the Hunter key page.",
    OUT_OF_CREDITS: "Your Hunter credits for this month are used up. The LinkedIn links "
    "still work.",
    BUSY: "Hunter is busy. Try again in a minute.",
    UNAVAILABLE: "Hunter didn't answer. Try again in a minute.",
    CLAIMED: "This person asked Hunter not to share their email. Reach them on LinkedIn instead.",
    REJECTED: "Hunter couldn't search for that. Check the company name on the job.",
}

# Hunter's verification statuses → ours (email_contacts.verification).
VERIFICATION = {
    "valid": "valid",
    "invalid": "invalid",
    "accept_all": "risky",  # the server accepts every address, so no proof
    "webmail": "risky",
    "disposable": "risky",
    "unknown": "unknown",
}


class HunterError(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind
        self.message = MESSAGES[kind]


@dataclass(frozen=True)
class Email:
    address: str
    first_name: str
    last_name: str
    position: str
    confidence: int | None
    verification: str  # valid | invalid | risky | unknown

    @property
    def full_name(self) -> str:
        return " ".join(f"{self.first_name} {self.last_name}".split())


def verification_of(status: object) -> str:
    return VERIFICATION.get(str(status or "").lower(), "unknown")


def clean_address(value: object) -> str:
    """The address if it's a real-looking email, else "" (Hunter's data is outside input
    that ends up in a Gmail link)."""
    text = str(value or "").strip().lower()
    if not text or len(text) > MAX_EMAIL_CHARS:
        return ""
    try:
        validate_email(text)
    except ValidationError:
        return ""
    return text


def _text(value: object, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def _confidence(value: object) -> int | None:
    try:
        score = int(float(str(value)))
    except ValueError:
        return None
    return min(max(score, 0), 100)


def _error_id(response: httpx.Response) -> str:
    try:
        errors = response.json().get("errors") or []
    except (ValueError, AttributeError):
        return "unknown"
    first = errors[0] if isinstance(errors, list) and errors else {}
    return str(first.get("id") or "unknown")[:40] if isinstance(first, dict) else "unknown"


def _send(path: str, key: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    """One GET; a failure is counted for /status (its kind only)."""
    try:
        return _call(path, key, params)
    except HunterError as exc:
        provider_errors.record("hunter", exc.kind)
        raise


def _call(path: str, key: str, params: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    """One GET, retried once after a short wait if Hunter says 403 (its rate limit)."""
    outside.guard("Hunter")
    headers = {"X-API-KEY": key, "Accept": "application/json"}

    def call() -> httpx.Response:
        try:
            return httpx.get(BASE_URL + path, params=params, headers=headers, timeout=TIMEOUT)
        except httpx.HTTPError as exc:
            logger.warning("hunter call failed path=%s error=%s", path, type(exc).__name__)
            raise HunterError(UNAVAILABLE) from exc

    response = call()
    if response.status_code == 403:
        time.sleep(RETRY_WAIT_S)
        response = call()
    status = response.status_code
    if status == 401:
        raise HunterError(INVALID)
    if status == 403:
        raise HunterError(BUSY)
    if status == 429:
        raise HunterError(OUT_OF_CREDITS)
    if status == 451:
        raise HunterError(CLAIMED)
    if status == 404:
        return 404, {}
    if status in (400, 422):
        logger.warning("hunter refused path=%s status=%s id=%s", path, status, _error_id(response))
        raise HunterError(REJECTED)
    if status >= 400:
        logger.warning("hunter call failed path=%s status=%s", path, status)
        raise HunterError(UNAVAILABLE)
    try:
        body = response.json()
    except ValueError as exc:
        logger.warning("hunter call failed path=%s error=not-json", path)
        raise HunterError(UNAVAILABLE) from exc
    return status, body if isinstance(body, dict) else {}


def _data(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def _where(domain: str, company: str) -> dict[str, str]:
    """Hunter takes a domain or a company name; the domain is more precise."""
    if domain:
        return {"domain": domain}
    if company:
        return {"company": company[:200]}
    raise ValueError("a domain or a company name is needed")


# --- The account (free) ---


def credits_from(body: dict[str, Any]) -> int | None:
    """Credits left this month from /account. One shared pool shows as
    `requests.credits`; otherwise searches are what lookups spend."""
    requests = _data(body).get("requests")
    if not isinstance(requests, dict):
        return None
    pool = requests.get("credits") or requests.get("searches")
    if not isinstance(pool, dict):
        return None
    try:
        if pool.get("remaining") is not None:
            left = float(pool["remaining"])
        elif pool.get("available") is not None:
            left = float(pool["available"]) - float(pool.get("used") or 0)
        else:
            return None
    except (TypeError, ValueError):
        return None
    return max(0, math.floor(left))  # half credits (verifications) round down


def credits_left(key: str) -> int | None:
    """Test a key and read what's left, without spending anything. Raises HunterError
    (INVALID for a bad key)."""
    _, body = _send("/account", key)
    return credits_from(body)


# --- Email Finder (1 credit, only when found) ---


def find_email(
    key: str, *, first_name: str, last_name: str, domain: str = "", company: str = ""
) -> Email | None:
    params = {"first_name": first_name, "last_name": last_name, **_where(domain, company)}
    status, body = _send("/email-finder", key, params)
    data = _data(body) if status != 404 else {}
    address = clean_address(data.get("email"))
    if not address:
        return None
    verification = data.get("verification")
    return Email(
        address=address,
        first_name=_text(data.get("first_name")) or first_name,
        last_name=_text(data.get("last_name")) or last_name,
        position=_text(data.get("position")),
        confidence=_confidence(data.get("score")),
        verification=verification_of(
            verification.get("status") if isinstance(verification, dict) else None
        ),
    )


# --- Domain Search, HR only (1 credit per email returned) ---


def hr_emails(key: str, *, domain: str = "", company: str = "", limit: int = 3) -> list[Email]:
    """People in HR with a personal (named) address: the email greets them by name."""
    if not 1 <= limit <= FREE_PLAN_RESULTS:
        raise ValueError(f"limit must be from 1 to {FREE_PLAN_RESULTS}")
    params = {"department": "hr", "type": "personal", "limit": str(limit)}
    status, body = _send("/domain-search", key, {**params, **_where(domain, company)})
    items = _data(body).get("emails") if status != 404 else []
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        address = clean_address(item.get("value"))
        if not address:
            continue
        verification = item.get("verification")
        out.append(
            Email(
                address=address,
                first_name=_text(item.get("first_name")),
                last_name=_text(item.get("last_name")),
                position=_text(item.get("position")),
                confidence=_confidence(item.get("confidence")),
                verification=verification_of(
                    verification.get("status") if isinstance(verification, dict) else None
                ),
            )
        )
    return out[:limit]


# --- Email Verifier (half a credit) ---


def verify(key: str, address: str) -> str:
    """valid | invalid | risky | unknown. "unknown" when Hunter couldn't finish (202, 222):
    that isn't charged."""
    status, body = _send("/email-verifier", key, {"email": address})
    if status in (202, 222):
        return "unknown"
    return verification_of(_data(body).get("status"))
