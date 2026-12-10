# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json

import httpx
import jwt
import pytest
import respx
from django.conf import settings

from shortlist.runs import ai_client


@respx.mock
def test_calls_carry_a_fresh_service_token() -> None:
    route = respx.post("http://ai.test/v1/profile/extract").respond(json={"profile": {}})
    ai_client.extract_profile("[NAME] built things", "u1")

    request = route.calls.last.request
    assert json.loads(request.content) == {"text": "[NAME] built things", "user_id": "u1"}
    token = request.headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(
        token, settings.AI_JWT_SECRET, algorithms=["HS256"], audience="shortlist-ai"
    )
    assert claims["sub"] == "service:web"
    assert claims["scope"] == "internal"
    assert claims["exp"] - claims["iat"] == 120


@respx.mock
def test_embed_and_search_payloads() -> None:
    embed = respx.post("http://ai.test/v1/embed").respond(json={"embedded": 2, "model": "m"})
    search = respx.post("http://ai.test/v1/evidence/search").respond(json={"results": [[]]})
    ai_client.embed_evidence("u1", ["e1"])
    ai_client.search_evidence("u1", ["Django"], k=2)
    assert json.loads(embed.calls.last.request.content) == {
        "user_id": "u1",
        "evidence_ids": ["e1"],
    }
    assert json.loads(search.calls.last.request.content) == {
        "user_id": "u1",
        "queries": ["Django"],
        "k": 2,
    }


@respx.mock
@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (429, {"detail": "Today's free runs are used up."}, "Today's free runs are used up."),
        (429, {}, ai_client.BUSY),
        (429, {"detail": {"code": 1}}, ai_client.BUSY),
        (502, {"detail": "Traceback: secret internals"}, ai_client.UNAVAILABLE),
        (503, {}, ai_client.UNAVAILABLE),
        (503, {"detail": {"code": "overloaded"}}, ai_client.OVERLOADED),
        (503, {"detail": {"code": "something else"}}, ai_client.UNAVAILABLE),
        (422, {"detail": "Empty query."}, "Empty query."),
        (422, {"detail": [{"loc": ["body"], "msg": "bad"}]}, ai_client.UNAVAILABLE),
    ],
)
def test_errors_become_safe_messages(status: int, body: dict[str, object], message: str) -> None:
    respx.post("http://ai.test/v1/profile/extract").respond(status_code=status, json=body)
    with pytest.raises(ai_client.AIServiceError) as info:
        ai_client.extract_profile("x")
    assert info.value.message == message
    assert info.value.status == status


@respx.mock
def test_network_errors_become_safe_messages() -> None:
    respx.post("http://ai.test/v1/profile/extract").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ai_client.AIServiceError) as info:
        ai_client.extract_profile("x")
    assert info.value.message == ai_client.UNAVAILABLE
