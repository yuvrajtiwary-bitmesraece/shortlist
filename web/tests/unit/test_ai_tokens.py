# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import uuid
from datetime import UTC, datetime

import jwt
import pytest
from django.test import override_settings

from shortlist.runs import ai_tokens

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _decode(token: str) -> dict:
    return jwt.decode(
        token,
        SECRET,
        algorithms=["HS256"],
        audience="shortlist-ai",
        issuer="shortlist-web",
        options={"verify_exp": False},
    )


def test_contract_values_match_the_spec() -> None:
    # The AI service checks these exact strings (spec 3.2).
    assert ai_tokens.ISSUER == "shortlist-web"
    assert ai_tokens.AUDIENCE == "shortlist-ai"
    assert ai_tokens.USER_SCOPE == "runs"
    assert ai_tokens.SERVICE_SCOPE == "internal"
    assert ai_tokens.SERVICE_SUBJECT == "service:web"


def test_user_token_claims() -> None:
    user_id = uuid.uuid4()
    claims = _decode(ai_tokens.issue_user_token(user_id, now=NOW))
    assert claims["sub"] == str(user_id)
    assert claims["scope"] == "runs"
    assert claims["iat"] == int(NOW.timestamp())
    assert claims["exp"] - claims["iat"] == 600  # 10 minutes


def test_service_token_claims() -> None:
    claims = _decode(ai_tokens.issue_service_token(now=NOW))
    assert claims["sub"] == "service:web"
    assert claims["scope"] == "internal"
    assert claims["exp"] - claims["iat"] == 120  # 2 minutes


def test_token_uses_hs256() -> None:
    token = ai_tokens.issue_service_token(now=NOW)
    assert jwt.get_unverified_header(token)["alg"] == "HS256"


def test_token_fails_with_another_secret() -> None:
    token = ai_tokens.issue_user_token(uuid.uuid4(), now=NOW)
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(
            token,
            "a-different-secret-that-is-32-bytes-long",
            algorithms=["HS256"],
            audience="shortlist-ai",
            options={"verify_exp": False},
        )


def test_current_token_is_not_expired() -> None:
    token = ai_tokens.issue_user_token(uuid.uuid4())
    jwt.decode(token, SECRET, algorithms=["HS256"], audience="shortlist-ai", issuer="shortlist-web")


@override_settings(AI_JWT_SECRET="")
def test_missing_secret_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="AI_JWT_SECRET"):
        ai_tokens.issue_service_token()
