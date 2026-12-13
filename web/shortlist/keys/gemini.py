# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Checking a user's Gemini key (spec 3.12: "On save: validate with a tiny call").

The check lists one model (`GET /v1beta/models?pageSize=1`): it needs a working key,
generates nothing, and doesn't use the free daily request limit. The key goes in the
`x-goog-api-key` header, never in the URL.

Checked against the live API in December 2026 (tests/fixtures/gemini): a key Google
doesn't recognise gets **400** with reason `API_KEY_INVALID`, not 401; a request
without access gets 403 `PERMISSION_DENIED`. Both mean "not a key we can use".

Two 403s get their own message, because pasting the key again can't fix them (Google's
AI Studio docs, troubleshooting#free-tier-unavailable and verification, 2026-12-09): a
project Google keeps off its free tier ("The Gemini API free tier is not available for
this project...") and one waiting for a phone check (reason
`FREE_TIER_VERIFICATION_REQUIRED`).
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from shortlist.common import outside

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_S = 8.0
CONNECT_TIMEOUT_S = 4.0

INVALID = "invalid"
NO_FREE_TIER = "no_free_tier"
VERIFY = "verify"
BUSY = "busy"
UNAVAILABLE = "unavailable"

REFUSED = (
    "Google didn't accept this key. In AI Studio, open API Keys, copy the key with its "
    "copy button and paste all of it."
)
MESSAGES = {
    NO_FREE_TIER: "Google doesn't give this key's project its free tier, so the key can't be "
    "used without billing. Don't set up billing: see “AI Studio says the free tier isn't "
    "available” under If something goes wrong, below.",
    VERIFY: "Google wants this project verified with a phone before its free tier works. "
    "See “AI Studio asks me to verify my project” under If something goes wrong, below, "
    "then test the key again.",
    BUSY: "Google is busy right now. Try again in a minute.",
    UNAVAILABLE: "We couldn't reach Google just now. Try again in a minute.",
}


@dataclass
class GeminiError(Exception):
    kind: str

    @property
    def message(self) -> str:
        return REFUSED if self.kind == INVALID else MESSAGES[self.kind]


def _error(response: "httpx.Response") -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _reason(response: "httpx.Response") -> str:
    details = _error(response).get("details", [])
    for item in details if isinstance(details, list) else []:
        if isinstance(item, dict) and item.get("reason"):
            return str(item["reason"])
    return ""


def _refusal(response: "httpx.Response") -> str:
    """Which kind of 403 this is."""
    if _reason(response) == "FREE_TIER_VERIFICATION_REQUIRED":
        return VERIFY
    if "free tier" in str(_error(response).get("message", "")).lower():
        return NO_FREE_TIER
    return INVALID


def check_key(key: str) -> None:
    """Raise GeminiError unless Google accepts `key`."""
    import httpx

    outside.guard("Gemini")
    try:
        response = outside.client().get(
            f"{BASE_URL}/models",
            params={"pageSize": 1},
            headers={"x-goog-api-key": key},
            timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
        )
    except httpx.HTTPError as exc:
        logger.warning("gemini key check failed error=%s", type(exc).__name__)
        raise GeminiError(UNAVAILABLE) from exc
    if response.status_code == 200:
        return
    if response.status_code == 403:
        raise GeminiError(_refusal(response))
    if response.status_code == 401 or (
        response.status_code == 400 and _reason(response) == "API_KEY_INVALID"
    ):
        raise GeminiError(INVALID)
    if response.status_code == 429:
        raise GeminiError(BUSY)
    logger.warning("gemini key check status=%s", response.status_code)
    raise GeminiError(UNAVAILABLE)
