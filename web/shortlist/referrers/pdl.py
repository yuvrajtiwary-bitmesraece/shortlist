"""People Data Labs client (spec 3.9): the free cleaners and Person Search.

Checked against PDL's docs in December 2026 (docs/spec-deltas.md):
- The key goes in the X-Api-Key header, never in a URL.
- Person Search is a POST with a JSON body. It costs 1 credit per person returned;
  nothing returned costs nothing. Results come back in PDL's own order (profile
  completeness): there's no sort and no custom scoring.
- The company and school cleaners are free (GET with query parameters) and answer 404
  when nothing matches.
- 401 means a bad key, 402 no credits left, 429 too many requests (about 10 a minute).
- Credits left come back in the x-totallimit-remaining header.

Nothing from PDL is logged except status codes and error types.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from shortlist.common import outside
from shortlist.ops import provider_errors

logger = logging.getLogger(__name__)

BASE_URL = "https://api.peopledatalabs.com/v5"
TIMEOUT = httpx.Timeout(8.0, connect=4.0)
RETRY_WAIT_S = 2.0
MAX_SIZE = 100  # PDL's limit per search; we never ask for more than 5
KEY_CHECK_WEBSITE = "peopledatalabs.com"  # a company the cleaner always knows

# Only what we store or rank on (spec 3.9 privacy): no emails, phones or addresses.
SEARCH_FIELDS = (
    "id",
    "full_name",
    "job_title",
    "job_title_role",
    "job_title_sub_role",
    "job_title_levels",
    "job_company_website",
    "job_start_date",
    "job_last_verified",
    "linkedin_url",
    "education.school.name",
    "location_locality",
)

INVALID = "invalid"
OUT_OF_CREDITS = "out_of_credits"
BUSY = "busy"
UNAVAILABLE = "unavailable"

MESSAGES = {
    INVALID: "PDL didn't accept your key. Add it again on the PDL key page.",
    OUT_OF_CREDITS: "Your PDL credits for this month are used up. The free LinkedIn links "
    "below still work.",
    BUSY: "PDL is busy. Try again in a minute.",
    UNAVAILABLE: "PDL didn't answer. Try again in a minute.",
}


class PDLError(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind
        self.message = MESSAGES[kind]


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any]
    credits_left: int | None
    credits_spent: int | None


def _int_header(response: httpx.Response, name: str) -> int | None:
    value = response.headers.get(name, "").strip()
    try:
        return int(value)
    except ValueError:
        return None


def _send(
    method: str,
    path: str,
    key: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> Reply:
    """One call; a failure is counted for /status (its kind only)."""
    try:
        return _call(method, path, key, params=params, payload=payload)
    except PDLError as exc:
        provider_errors.record("pdl", exc.kind)
        raise


def _call(
    method: str,
    path: str,
    key: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> Reply:
    """One call, retried once after a short wait if PDL says 429 (spec 8)."""
    outside.guard("People Data Labs")
    headers = {"X-Api-Key": key, "Accept": "application/json"}

    def call() -> httpx.Response:
        try:
            return httpx.request(
                method,
                BASE_URL + path,
                params=params,
                json=payload,
                headers=headers,
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:
            logger.warning("pdl call failed path=%s error=%s", path, type(exc).__name__)
            raise PDLError(UNAVAILABLE) from exc

    response = call()
    if response.status_code == 429:
        time.sleep(RETRY_WAIT_S)
        response = call()
    status = response.status_code
    left = _int_header(response, "x-totallimit-remaining")
    spent = _int_header(response, "x-call-credits-spent")
    if status in (401, 403):
        raise PDLError(INVALID)
    if status == 402:
        raise PDLError(OUT_OF_CREDITS)
    if status == 429:
        raise PDLError(BUSY)
    if status == 404:  # nothing matched; not billed
        return Reply(404, {}, left, spent)
    if status >= 400:
        logger.warning(
            "pdl call failed path=%s status=%s type=%s", path, status, _error_type(response)
        )
        raise PDLError(UNAVAILABLE)
    try:
        body = response.json()
    except ValueError as exc:
        logger.warning("pdl call failed path=%s error=not-json", path)
        raise PDLError(UNAVAILABLE) from exc
    return Reply(status, body if isinstance(body, dict) else {}, left, spent)


def _error_type(response: httpx.Response) -> str:
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        return "unknown"
    return str(error.get("type") or "unknown")[:40] if isinstance(error, dict) else "unknown"


def domain_of(website: str) -> str:
    """The bare domain PDL's job_company_website uses: "https://www.Razorpay.com/careers"
    becomes "razorpay.com"."""
    text = (website or "").strip().lower()
    if not text:
        return ""
    host = urlsplit(text if "//" in text else f"//{text}").hostname or ""
    return host.removeprefix("www.")


# --- Cleaners (free) ---


@dataclass(frozen=True)
class Company:
    name: str
    domain: str
    linkedin_url: str


@dataclass(frozen=True)
class School:
    name: str
    linkedin_url: str


def clean_company(key: str, *, name: str = "", website: str = "") -> Company | None:
    """PDL's canonical company for a name or website, or None if it doesn't know it."""
    params = {"website": website} if website else {"name": name}
    reply = _send("GET", "/company/clean", key, params=params)
    if reply.status == 404 or not reply.body:
        return None
    body = reply.body
    return Company(
        name=str(body.get("name") or ""),
        domain=domain_of(str(body.get("website") or "")),
        linkedin_url=str(body.get("linkedin_url") or ""),
    )


def clean_school(key: str, *, name: str) -> School | None:
    reply = _send("GET", "/school/clean", key, params={"name": name})
    if reply.status == 404 or not reply.body:
        return None
    return School(
        name=str(reply.body.get("name") or "").strip().lower(),
        linkedin_url=str(reply.body.get("linkedin_url") or ""),
    )


def check_key(key: str) -> int | None:
    """Test a key without spending credits (the cleaners are free). Returns the credits
    PDL says are left, if it says. Raises PDLError (INVALID for a bad key)."""
    reply = _send("GET", "/company/clean", key, params={"website": KEY_CHECK_WEBSITE})
    return reply.credits_left


# --- Person Search (1 credit per person returned) ---


@dataclass(frozen=True)
class SearchResult:
    people: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    credits_left: int | None = None
    credits_spent: int = 0


def search(key: str, query: dict[str, Any], size: int) -> SearchResult:
    if not 1 <= size <= MAX_SIZE:
        raise ValueError(f"size must be from 1 to {MAX_SIZE}")
    payload = {"query": query, "size": size, "data_include": ",".join(SEARCH_FIELDS)}
    reply = _send("POST", "/person/search", key, payload=payload)
    data = reply.body.get("data") if reply.status != 404 else []
    people = [p for p in data or [] if isinstance(p, dict)]
    spent = reply.credits_spent if reply.credits_spent is not None else len(people)
    return SearchResult(
        people=people,
        total=int(reply.body.get("total") or 0) if reply.body else 0,
        credits_left=reply.credits_left,
        credits_spent=spent,
    )
