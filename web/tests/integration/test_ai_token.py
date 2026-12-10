# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""POST /ai/token: session + CSRF in, a 10-minute AI-service token out. Needs Postgres (CI)."""

import jwt
import pytest
from django.conf import settings
from django.test import Client

from shortlist.accounts.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return User.objects.create_user("someone@example.com")


def test_signed_in_user_gets_a_token_for_themselves(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post("/ai/token")
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    body = response.json()
    assert body["expires_in"] == 600
    claims = jwt.decode(
        body["token"],
        settings.AI_JWT_SECRET,
        algorithms=["HS256"],
        audience="shortlist-ai",
        issuer="shortlist-web",
    )
    assert claims["sub"] == str(user.pk)
    assert claims["scope"] == "runs"


def test_token_request_without_csrf_is_rejected(user: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    assert client.post("/ai/token").status_code == 403


def test_token_request_with_csrf_token_works(user: User) -> None:
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    client.get("/")  # sets the csrftoken cookie
    csrf = client.cookies["csrftoken"].value
    response = client.post("/ai/token", headers={"X-CSRFToken": csrf})
    assert response.status_code == 200


def test_healthz_reaches_the_database(client: Client, django_assert_num_queries) -> None:
    with django_assert_num_queries(1):
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["database"] == "ok"
    assert 'desc="1 queries"' in response["Server-Timing"]
