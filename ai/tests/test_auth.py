# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import base64
import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from shortlist_ai import auth

from .conftest import bearer, make_token


def test_contract_values_match_the_web_service() -> None:
    # web/shortlist/runs/ai_tokens.py issues tokens with these exact values (spec 3.2).
    assert auth.ISSUER == "shortlist-web"
    assert auth.AUDIENCE == "shortlist-ai"
    assert auth.USER_SCOPE == "runs"
    assert auth.SERVICE_SCOPE == "internal"
    assert auth.SERVICE_SUBJECT == "service:web"


def test_valid_user_token(client: TestClient) -> None:
    user_id = str(uuid.uuid4())
    response = client.get("/v1/me", headers=bearer(make_token(sub=user_id)))
    assert response.status_code == 200
    assert response.json() == {"user_id": user_id}


def test_missing_token(client: TestClient) -> None:
    response = client.get("/v1/me")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_token_in_the_url_is_ignored(client: TestClient) -> None:
    assert client.get(f"/v1/me?token={make_token()}").status_code == 401


def test_non_bearer_scheme(client: TestClient) -> None:
    response = client.get("/v1/me", headers={"Authorization": f"Basic {make_token()}"})
    assert response.status_code == 401


def test_expired_token(client: TestClient) -> None:
    past = int(time.time()) - 3600
    response = client.get("/v1/me", headers=bearer(make_token(iat=past - 600, exp=past)))
    assert response.status_code == 401
    assert response.json()["detail"] == "Token expired."


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-else"},
        {"iss": "someone-else"},
        {"scope": None},
        {"exp": None},
        {"sub": None},
    ],
    ids=["wrong-audience", "wrong-issuer", "no-scope", "no-expiry", "no-subject"],
)
def test_invalid_claims(client: TestClient, overrides: dict) -> None:
    response = client.get("/v1/me", headers=bearer(make_token(**overrides)))
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token."


def test_wrong_secret(client: TestClient) -> None:
    token = make_token(secret="an-attacker-secret-that-is-32-bytes-long")
    assert client.get("/v1/me", headers=bearer(token)).status_code == 401


def test_alg_none_is_rejected(client: TestClient) -> None:
    def b64(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    now = int(time.time())
    claims = {
        "iss": "shortlist-web",
        "aud": "shortlist-ai",
        "sub": str(uuid.uuid4()),
        "scope": "runs",
        "iat": now,
        "exp": now + 600,
    }
    unsigned = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims)}."
    assert client.get("/v1/me", headers=bearer(unsigned)).status_code == 401


def test_service_token_cannot_act_as_a_user(client: TestClient) -> None:
    token = make_token(sub="service:web", scope="internal")
    assert client.get("/v1/me", headers=bearer(token)).status_code == 403


def test_user_scope_needs_a_user_id(client: TestClient) -> None:
    token = make_token(sub="service:web", scope="runs")
    assert client.get("/v1/me", headers=bearer(token)).status_code == 403


def test_user_token_cannot_call_internal_endpoints(client: TestClient) -> None:
    assert client.get("/internal/ping", headers=bearer(make_token())).status_code == 403


def test_service_token_calls_internal_endpoints(client: TestClient) -> None:
    token = make_token(sub="service:web", scope="internal", exp=int(time.time()) + 120)
    response = client.get("/internal/ping", headers=bearer(token))
    assert response.status_code == 200
    assert response.json() == {"caller": "service:web"}
