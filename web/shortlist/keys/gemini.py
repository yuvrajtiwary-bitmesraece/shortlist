"""Checking a user's Gemini key (spec 3.12: "On save: validate with a tiny call").

The check lists one model (`GET /v1beta/models?pageSize=1`): it needs a working key,
generates nothing, and doesn't use the free daily request limit. The key goes in the
`x-goog-api-key` header, never in the URL.

Checked against the live API in December 2026 (tests/fixtures/gemini): a key Google
doesn't recognise gets **400** with reason `API_KEY_INVALID`, not 401; a request
without access gets 403 `PERMISSION_DENIED`. Both mean "not a key we can use".
"""

import logging
from dataclasses import dataclass

import httpx

from shortlist.common import outside

logger = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = httpx.Timeout(8.0, connect=4.0)

INVALID = "invalid"
BUSY = "busy"
UNAVAILABLE = "unavailable"

REFUSED = (
    "Google didn't accept this key. In AI Studio, open Get API key, copy the key with its "
    "copy button and paste all of it."
)
MESSAGES = {
    BUSY: "Google is busy right now. Try again in a minute.",
    UNAVAILABLE: "We couldn't reach Google just now. Try again in a minute.",
}


@dataclass
class GeminiError(Exception):
    kind: str

    @property
    def message(self) -> str:
        return REFUSED if self.kind == INVALID else MESSAGES[self.kind]


def _reason(response: httpx.Response) -> str:
    try:
        details = response.json().get("error", {}).get("details", [])
    except ValueError:
        return ""
    for item in details if isinstance(details, list) else []:
        if isinstance(item, dict) and item.get("reason"):
            return str(item["reason"])
    return ""


def check_key(key: str) -> None:
    """Raise GeminiError unless Google accepts `key`."""
    outside.guard("Gemini")
    try:
        response = httpx.get(
            f"{BASE_URL}/models",
            params={"pageSize": 1},
            headers={"x-goog-api-key": key},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        logger.warning("gemini key check failed error=%s", type(exc).__name__)
        raise GeminiError(UNAVAILABLE) from exc
    if response.status_code == 200:
        return
    if response.status_code in (401, 403) or (
        response.status_code == 400 and _reason(response) == "API_KEY_INVALID"
    ):
        raise GeminiError(INVALID)
    if response.status_code == 429:
        raise GeminiError(BUSY)
    logger.warning("gemini key check status=%s", response.status_code)
    raise GeminiError(UNAVAILABLE)
