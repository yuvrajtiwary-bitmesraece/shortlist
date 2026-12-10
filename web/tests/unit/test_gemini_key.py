# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Checking a Gemini key on save (spec 3.12). Google's replies are real ones
(tests/fixtures/gemini, December 2026), replayed with respx."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from shortlist.keys import gemini, guides, validators

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "gemini"
MODELS = "https://generativelanguage.googleapis.com/v1beta/models"
KEY = "AIzaSyTestKeyNotReal000000000000000abcd"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@respx.mock
def test_a_working_key_passes_and_goes_in_a_header() -> None:
    route = respx.get(MODELS).respond(200, json={"models": [{"name": "models/x"}]})
    assert validators.check("gemini", KEY) == validators.Check(True)
    request = route.calls.last.request
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url) and request.url.params["pageSize"] == "1"


@respx.mock
@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (httpx.Response(400, json=fixture("error_400_key_invalid.json")), gemini.REFUSED),
        (httpx.Response(403, json=fixture("error_403_denied.json")), gemini.REFUSED),
        (httpx.Response(401), gemini.REFUSED),
        (httpx.Response(400, json={"error": {"details": []}}), gemini.MESSAGES[gemini.UNAVAILABLE]),
        (httpx.Response(429), gemini.MESSAGES[gemini.BUSY]),
        (httpx.Response(503), gemini.MESSAGES[gemini.UNAVAILABLE]),
    ],
)
def test_what_google_says_becomes_a_plain_message(reply: httpx.Response, message: str) -> None:
    respx.get(MODELS).mock(return_value=reply)
    check = validators.check("gemini", KEY)
    assert (check.ok, check.message) == (False, message)
    assert check.fix == ("key-refused" if message == gemini.REFUSED else "busy")


# Not captured from a live key (we have no such project). The first message is Google's
# wording as users quote it on Google's AI developer forum (December 2026); for the
# second, only the reason comes from Google's docs and the message is a stand-in.
NO_FREE_TIER = {
    "error": {
        "code": 403,
        "message": "The Gemini API free tier is not available for this project. To use the "
        "Gemini API, please set up billing to upgrade to the paid tier.",
        "status": "PERMISSION_DENIED",
    }
}
VERIFY = {
    "error": {
        "code": 403,
        "message": "Verify this project to use the Gemini API free tier.",
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "FREE_TIER_VERIFICATION_REQUIRED",
                "domain": "googleapis.com",
            }
        ],
    }
}


@respx.mock
@pytest.mark.parametrize(
    ("body", "kind"),
    [(NO_FREE_TIER, gemini.NO_FREE_TIER), (VERIFY, gemini.VERIFY)],
)
def test_a_project_without_the_free_tier_says_so(body: dict[str, Any], kind: str) -> None:
    """Pasting the key again can't fix these, so they don't say "paste all of it"."""
    respx.get(MODELS).respond(403, json=body)
    check = validators.check("gemini", KEY)
    assert check == validators.Check(False, gemini.MESSAGES[kind], validators.GEMINI_FIXES[kind])
    assert "billing" not in check.message or "Don't set up billing" in check.message
    # The message names the answer that opens below it, word for word.
    fix = next(fix for fix in guides.GEMINI.fixes if fix.anchor == check.fix)
    named = check.message.split("“")[1].split("”")[0]
    assert fix.problem.startswith(named)


@respx.mock
def test_no_answer_from_google() -> None:
    respx.get(MODELS).mock(side_effect=httpx.ConnectTimeout("slow"))
    check = validators.check("gemini", KEY)
    assert not check.ok and check.message == gemini.MESSAGES[gemini.UNAVAILABLE]
