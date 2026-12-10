# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""QStash signature checks on the AI service's internal endpoints (spec 3.13, 7)."""

from typing import Any

import httpx
import pytest

from shortlist_ai.app import create_app
from shortlist_ai.auth import qstash_signed
from shortlist_ai.settings import Settings

from .conftest import SECRET
from .qstash_sign import AI_BASE, NEXT_KEY, SETTINGS, signature

PATH = "/internal/runs/0190a5b2-0000-7000-8000-000000000001/execute"
BODY = b'{"run_id":"0190a5b2-0000-7000-8000-000000000001"}'


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {**SETTINGS, **overrides}
    return Settings(_env_file=None, ai_jwt_secret=SECRET, **values)


def test_a_signature_for_this_url_and_body_passes() -> None:
    assert qstash_signed(settings(), signature(AI_BASE + PATH, BODY), BODY, PATH)


def test_the_next_key_passes_too_after_a_rotation() -> None:
    assert qstash_signed(settings(), signature(AI_BASE + PATH, BODY, key=NEXT_KEY), BODY, PATH)


@pytest.mark.parametrize(
    ("url", "body", "key"),
    [
        (AI_BASE + "/internal/runs/other/execute", BODY, None),  # another URL
        ("https://elsewhere.example" + PATH, BODY, None),  # another host
        (AI_BASE + PATH, b'{"run_id":"changed"}', None),  # another body
        (AI_BASE + PATH, BODY, "not_the_signing_key_000000000000000000"),
    ],
)
def test_anything_else_is_refused(url: str, body: bytes, key: str | None) -> None:
    token = signature(url, body, key=key) if key else signature(url, body)
    assert not qstash_signed(settings(), token, BODY, PATH)


def test_expired_and_missing_signatures_are_refused() -> None:
    expired = signature(AI_BASE + PATH, BODY, expires_in=-60)
    assert not qstash_signed(settings(), expired, BODY, PATH)
    assert not qstash_signed(settings(), "", BODY, PATH)


def test_without_signing_keys_nothing_passes() -> None:
    unset = settings(qstash_current_signing_key=None, qstash_next_signing_key=None)
    assert not qstash_signed(unset, signature(AI_BASE + PATH, BODY), BODY, PATH)


async def test_the_endpoint_refuses_an_unsigned_request() -> None:
    app = create_app(settings())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=AI_BASE) as client:
        response = await client.post(PATH, content=BODY)
    assert response.status_code == 401
