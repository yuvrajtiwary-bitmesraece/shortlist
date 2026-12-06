"""Checking a Gemini key on save (spec 3.12). Google's replies are real ones
(tests/fixtures/gemini, December 2026), replayed with respx."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from shortlist.keys import gemini, validators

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
    assert validators.check("gemini", KEY) == validators.Check(False, message)


@respx.mock
def test_no_answer_from_google() -> None:
    respx.get(MODELS).mock(side_effect=httpx.ConnectTimeout("slow"))
    check = validators.check("gemini", KEY)
    assert not check.ok and check.message == gemini.MESSAGES[gemini.UNAVAILABLE]
