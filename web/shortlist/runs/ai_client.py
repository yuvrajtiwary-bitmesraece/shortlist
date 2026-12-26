# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Server-to-server calls from web to the AI service (spec 3.1, 3.2).

Every call carries a fresh 2-minute service token. Errors become AIServiceError with a
message that's safe to show; the details go to the log, never to the user.
"""

import functools
import logging
from typing import TYPE_CHECKING, Any

from django.conf import settings

from shortlist.common import outside
from shortlist.common.text import storable

from .ai_tokens import issue_service_token

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

UNAVAILABLE = "Our AI service didn't answer. Please try again in a minute."
BUSY = "Our AI is busy right now. Please try again in a minute."
# The AI service kept getting Google's "overloaded" answer for its whole retry budget.
OVERLOADED = (
    "Google's Gemini is overloaded right now and didn't answer, even after 40 seconds of "
    "retries. It isn't a quota problem. Please try again in a few minutes."
)
# Longer than the AI service's retry budget (45 s), so web hears its answer.
TIMEOUT_S = 55


# One client per instance: a warm function reuses its connection to the AI service
# instead of a new TLS handshake for every call. A connection idle for 20 s is dropped,
# so one that sat in a frozen instance is never tried again. Made on the first call, so
# a page that doesn't call the AI service doesn't load httpx.
@functools.cache
def _client() -> "httpx.Client":
    import httpx

    return httpx.Client(limits=httpx.Limits(keepalive_expiry=20))


class AIServiceError(Exception):
    def __init__(self, message: str = UNAVAILABLE, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _post(path: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    import httpx

    outside.guard("the AI service")
    url = f"{settings.AI_BASE_URL}{path}"
    headers = {"Authorization": f"Bearer {issue_service_token()}"}
    try:
        response = _client().post(url, json=payload, headers=headers, timeout=timeout_s)
    except httpx.HTTPError as exc:
        logger.warning("ai call failed path=%s error=%s", path, type(exc).__name__)
        raise AIServiceError() from exc
    if response.status_code >= 400:
        logger.warning("ai call failed path=%s status=%s", path, response.status_code)
        # The AI service puts user-safe messages in "detail" for 4xx errors it raises:
        # a 429 says which limit (today's budget with its reset time, or the user's own
        # key's daily limit). A 429 without one (the platform's) is just "busy".
        # A 5xx detail is never shown as such, in case it carries internals; only the
        # AI service's "overloaded" code maps to web's own message.
        try:
            body = response.json()
        except ValueError:
            body = {}
        raw = body.get("detail") if isinstance(body, dict) else None
        detail = ""
        if response.status_code < 500 and isinstance(raw, str):
            detail = raw
        elif isinstance(raw, dict) and raw.get("code") == "overloaded":
            detail = OVERLOADED
        fallback = BUSY if response.status_code == 429 else UNAVAILABLE
        raise AIServiceError(detail or fallback, status=response.status_code)
    data: dict[str, Any] = storable(response.json())
    return data


def extract_profile(masked_text: str, user_id: Any = None) -> dict[str, Any]:
    """Structured profile from masked resume text (never send unmasked text). With
    `user_id`, the user's own Gemini key reads it when they saved one."""
    payload: dict[str, Any] = {"text": masked_text}
    if user_id is not None:
        payload["user_id"] = str(user_id)
    return _post("/v1/profile/extract", payload, timeout_s=TIMEOUT_S)


def embed_evidence(user_id: Any, evidence_ids: list[Any] | None = None) -> dict[str, Any]:
    """Embed the user's active evidence that has no embedding yet (or only `evidence_ids`)."""
    payload: dict[str, Any] = {"user_id": str(user_id)}
    if evidence_ids is not None:
        payload["evidence_ids"] = [str(i) for i in evidence_ids]
    return _post("/v1/embed", payload, timeout_s=TIMEOUT_S)


def parse_job(job_id: Any, user_id: Any) -> dict[str, Any]:
    """The job's parsed fields (parsed once, then cached on the job) and this user's
    deal-breakers."""
    payload = {"job_id": str(job_id), "user_id": str(user_id)}
    return _post("/v1/jobs/parse", payload, timeout_s=TIMEOUT_S)


def search_evidence(user_id: Any, queries: list[str], k: int = 3) -> dict[str, Any]:
    return _post(
        "/v1/evidence/search",
        {"user_id": str(user_id), "queries": queries, "k": k},
        timeout_s=TIMEOUT_S,
    )


def answer_questions(user_id: Any, job_id: Any, questions: list[str]) -> dict[str, Any]:
    """Drafted answers to application questions, each grounded in the user's evidence
    or flagged for the user to answer themselves."""
    return _post(
        "/v1/answers",
        {"user_id": str(user_id), "job_id": str(job_id), "questions": questions},
        timeout_s=TIMEOUT_S,
    )


def person_notes(user_id: Any, job_id: Any, people: list[dict[str, Any]]) -> dict[str, Any]:
    """Messages for named people ({"id", "first_name", "kinds"}): connection notes,
    referral requests and cold emails. Only an id, a first name and the kinds wanted
    leave web for each person: never their email address."""
    return _post(
        "/v1/outreach/people",
        {"user_id": str(user_id), "job_id": str(job_id), "people": people},
        timeout_s=TIMEOUT_S,
    )


def followups(
    user_id: Any, job_id: Any, round_: int, people: list[dict[str, str]]
) -> dict[str, Any]:
    """Follow-ups (round 1 or 2) for people the user reached ({"id", "first_name"}):
    the model's (checked) or the user's template. Never an address or a full name."""
    return _post(
        "/v1/followups/draft",
        {"user_id": str(user_id), "job_id": str(job_id), "round": round_, "people": people},
        timeout_s=TIMEOUT_S,
    )
