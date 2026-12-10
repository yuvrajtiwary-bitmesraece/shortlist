# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Users, the admin allowlist and the Google sign-in start. Needs Postgres (CI)."""

from urllib.parse import parse_qs, urlparse

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from shortlist.accounts.models import User

pytestmark = pytest.mark.django_db


def test_user_ids_are_uuid7_and_emails_lowercase() -> None:
    user = User.objects.create_user("Person@Example.com")
    assert user.pk.version == 7
    assert user.email == "person@example.com"
    assert not user.has_usable_password()  # Google is the only way in


def test_allowlisted_email_becomes_staff_on_sign_in(client: Client) -> None:
    user = User.objects.create_user("admin@example.com")  # in ADMIN_EMAILS (test settings)
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    client.force_login(user)  # fires user_logged_in, like a Google sign-in does
    user.refresh_from_db()
    assert user.is_staff and user.is_superuser
    assert client.get("/admin/").status_code == 200


def test_an_allowlisted_email_the_provider_didnt_verify_isnt_staff(client: Client) -> None:
    user = User.objects.create_user("admin@example.com")
    EmailAddress.objects.create(user=user, email=user.email, verified=False, primary=True)
    client.force_login(user)
    user.refresh_from_db()
    assert not user.is_staff and not user.is_superuser


def test_removed_email_loses_staff_on_next_sign_in(client: Client) -> None:
    user = User.objects.create_user("former@example.com", is_staff=True, is_superuser=True)
    client.force_login(user)
    user.refresh_from_db()
    assert not user.is_staff and not user.is_superuser


def test_admin_is_forbidden_for_normal_users(client: Client) -> None:
    client.force_login(User.objects.create_user("someone@example.com"))
    # The admin redirects to its login view, which allauth's guard turns into a 403.
    response = client.get("/admin/", follow=True)
    assert response.status_code == 403
    assert "You can't open this page" in response.content.decode()


def test_admin_sends_visitors_to_google_sign_in(client: Client) -> None:
    response = client.get("/admin/")
    assert response.status_code == 302
    login = client.get(response["Location"], follow=True)
    assert "Sign in with Google" in login.content.decode()


def test_sign_in_starts_a_pkce_flow_with_basic_scopes(client: Client) -> None:
    response = client.post("/accounts/google/login/")
    assert response.status_code == 302
    url = urlparse(response["Location"])
    assert url.netloc == "accounts.google.com"
    query = parse_qs(url.query)
    assert set(query["scope"][0].split()) == {"openid", "email", "profile"}  # nothing more
    assert query["client_id"] == ["test-client-id"]
    assert query["redirect_uri"] == ["http://testserver/accounts/google/login/callback/"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["prompt"] == ["select_account"]
    assert "state" in query


def test_opening_the_google_url_directly_does_not_start_sign_in(client: Client) -> None:
    response = client.get("/accounts/google/login/")
    assert response.status_code == 200  # a confirm page with a POST button, not a redirect
    assert "Continue to Google" in response.content.decode()


def test_sign_out_needs_a_post(client: Client) -> None:
    client.force_login(User.objects.create_user("someone@example.com"))
    client.get("/accounts/logout/")
    assert "_auth_user_id" in client.session
    client.post("/accounts/logout/")
    assert "_auth_user_id" not in client.session
