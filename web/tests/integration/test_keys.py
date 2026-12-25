# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Keys (spec 3.12): the guided Exa and Gemini screens, the instant test, encryption at
rest, deleting, rate limits, rotation and who can see what. Exa is mocked with respx.
Needs Postgres (CI)."""

import json
from datetime import timedelta
from importlib import import_module
from io import StringIO
from typing import Any
from uuid import uuid4

import pytest
import respx
from cryptography.fernet import Fernet
from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import crypto, ratelimit, request_cache
from shortlist.keys import services
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.keys.views import TOO_MANY_CHECKS
from shortlist.profiles.services import get_profile

pytestmark = pytest.mark.django_db

EXA_SEARCH = "https://api.exa.ai/search"
KEY = "exa-test-key-not-real-1234abcd"
SEARCHED = {"results": [], "costDollars": {"total": 0.004}}


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.keys@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.keys@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def test_key_pages_need_sign_in(client: Client) -> None:
    response = client.get("/keys/exa")
    assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_only_known_providers_have_a_screen(signed_in: Client) -> None:
    assert signed_in.get("/keys/gemini").status_code == 200  # Block 9
    assert signed_in.get("/keys/exa").status_code == 200  # delta 2026-12-08
    assert signed_in.get("/keys/nope").status_code == 404
    # No longer used (delta 2026-12-08).
    for gone in ("pdl", "hunter", "reoon"):
        assert signed_in.get(f"/keys/{gone}").status_code == 404, gone


def test_settings_offers_only_the_keys_shortlist_uses(signed_in: Client) -> None:
    page = signed_in.get("/settings").content.decode()
    assert "/keys/gemini" in page and "/keys/exa" in page
    for gone in ("People Data Labs", "/keys/pdl", "/keys/hunter"):
        assert gone not in page, gone


def test_the_exa_screen_has_the_four_steps(signed_in: Client) -> None:
    page = signed_in.get("/keys/exa").content.decode()
    for text in (
        "Open Exa ↗",
        "Signed up already? Open API Keys ↗",
        "https://dashboard.exa.ai/api-keys",
        "Sign in to Exa",
        'Click <span class="ui-label">Continue with Google</span>',
        "Copy your key",
        '<span class="ui-label">Create Key</span>',
        "Paste it here",
        'type="password"',
        "We test it",
        "It runs one small search, about $0.004 of your free Exa credit.",
        "Don&#x27;t add a payment method on Exa.",
        "If something goes wrong",
        'href="https://exa.ai/docs/admin/billing#starter-plan-credits"',
        "mailto:support@exa.ai",
    ):
        assert text in page, text
    # Text, not pictures (delta 2026-12-09), and no promise of a video.
    assert "<img" not in page and "<figure" not in page
    assert "video" not in page.lower()
    assert " open>" not in page  # every answer starts folded


def test_a_working_key_is_tested_encrypted_and_saved(signed_in: Client, user: User) -> None:
    with respx.mock:
        route = respx.post(EXA_SEARCH).respond(json=SEARCHED)
        response = signed_in.post("/keys/exa", {"key": f"  {KEY}\n"}, follow=True)
    request = route.calls.last.request
    assert request.headers["x-api-key"] == KEY
    assert json.loads(request.content)["type"] == "lite"
    assert json.loads(request.content)["numResults"] == 1
    credential = ApiCredential.objects.get(user=user, provider="exa")
    assert KEY not in credential.ciphertext and crypto.decrypt(credential.ciphertext) == KEY
    assert (credential.last4, credential.status) == ("abcd", "ok")
    assert list(SecurityEvent.objects.filter(user=user).values_list("type", flat=True)) == [
        "key_added"
    ]
    page = response.content.decode()
    assert "✓ Connected to Exa." in page
    assert "abcd" in page and KEY not in page


@pytest.mark.parametrize(
    ("status", "says", "fix"),
    [
        (401, "Exa didn&#x27;t accept this key.", "key-refused"),
        (402, "its credit is used up for this month", "credit"),
        (503, "Exa didn&#x27;t answer.", "busy"),
    ],
)
def test_a_key_exa_refuses_is_not_saved(
    signed_in: Client, user: User, status: int, says: str, fix: str
) -> None:
    with respx.mock:
        respx.post(EXA_SEARCH).respond(status, json={"error": "no"})
        response = signed_in.post("/keys/exa", {"key": KEY})
    page = response.content.decode()
    assert response.status_code == 200 and says in page and KEY not in page
    assert f'id="fix-{fix}" open>' in page  # the answer for it opens by itself
    assert not ApiCredential.objects.filter(user=user).exists()
    assert not SecurityEvent.objects.filter(user=user).exists()


def test_a_badly_pasted_key_never_reaches_exa(signed_in: Client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(EXA_SEARCH).respond(json=SEARCHED)
        response = signed_in.post("/keys/exa", {"key": "abc def ghi"})
    assert not route.called and "space or line break" in response.content.decode()


def test_key_checks_are_limited_to_ten_an_hour(signed_in: Client, user: User) -> None:
    for _ in range(ratelimit.KEY_VALIDATIONS.max_hits):
        ratelimit.hit(user, ratelimit.KEY_VALIDATIONS)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(EXA_SEARCH).respond(json=SEARCHED)
        response = signed_in.post("/keys/exa", {"key": KEY})
    assert not route.called
    assert TOO_MANY_CHECKS.replace("'", "&#x27;") in response.content.decode()


def test_deleting_a_key(signed_in: Client, user: User) -> None:
    services.save(user, "exa", KEY, now=timezone.now())
    response = signed_in.post("/keys/exa", {"action": "delete"}, follow=True)
    assert not ApiCredential.objects.filter(user=user).exists()
    assert "Your Exa key is deleted from Shortlist." in response.content.decode()
    assert list(
        SecurityEvent.objects.filter(user=user)
        .order_by("created_at")
        .values_list("type", flat=True)
    ) == ["key_added", "key_removed"]


def test_after_saving_the_user_goes_back_where_they_came_from(signed_in: Client) -> None:
    back = f"/jobs/{uuid4()}#referrers"
    with respx.mock:
        respx.post(EXA_SEARCH).respond(json=SEARCHED)
        response = signed_in.post("/keys/exa", {"key": KEY, "next": back})
        assert response["Location"] == back
        for away in ("https://evil.example/", "//evil.example/", "/\\evil.example/"):
            elsewhere = signed_in.post("/keys/exa", {"key": KEY, "next": away})
            assert elsewhere["Location"] == "/keys/exa"


def test_nobody_sees_another_users_key(client: Client, user: User, other: User) -> None:
    services.save(user, "exa", KEY, now=timezone.now())
    client.force_login(other)
    # The last 4 as the pages show them. A bare "abcd" can turn up by chance inside the
    # page's random tokens, which made this test fail now and then.
    last4 = '<span class="font-mono">abcd</span>'
    page = client.get("/keys/exa").content.decode()
    assert "Key ending" not in page and last4 not in page and KEY not in page
    settings_page = client.get("/settings").content.decode()
    assert "Not added" in settings_page and "key ending" not in settings_page
    assert last4 not in settings_page and KEY not in settings_page


def test_settings_lists_the_keys_by_their_last_four(signed_in: Client, user: User) -> None:
    services.save(user, "exa", KEY, now=timezone.now())
    page = signed_in.get("/settings").content.decode()
    assert "Connected · key ending" in page and "abcd" in page and KEY not in page


def test_a_key_whose_credit_is_used_up_says_so(signed_in: Client, user: User) -> None:
    credential = services.save(user, "exa", KEY, now=timezone.now())
    ApiCredential.objects.filter(pk=credential.pk).update(status="quota_exhausted")
    assert "Its free credit is used up for now" in signed_in.get("/keys/exa").content.decode()
    assert "Credits used up this month" in signed_in.get("/settings").content.decode()


def test_a_key_whose_credit_came_back_is_connected(signed_in: Client, user: User) -> None:
    """Exa's credit comes back on the 1st, and the key is used again from then on: the
    pages still called it used up until someone searched with it."""
    credential = services.save(user, "exa", KEY, now=timezone.now())
    ApiCredential.objects.filter(pk=credential.pk).update(
        status="quota_exhausted", credits_checked_at=timezone.now() - timedelta(days=32)
    )
    page = signed_in.get("/keys/exa").content.decode()
    assert "✓ Connected" in page and "Its free credit is used up" not in page
    settings_page = signed_in.get("/settings").content.decode()
    assert "Connected · key ending" in settings_page and "Credits used up" not in settings_page


def test_pdl_and_hunter_keys_saved_before_are_forgotten(user: User) -> None:
    now = timezone.now()
    services.save(user, "gemini", "gemini-test-key-not-real-0000", now=now)
    services.save(user, "exa", KEY, now=now)
    services.save(user, "pdl", "pdl-test-key-not-real-0000", now=now)
    services.save(user, "hunter", "hunter-test-key-not-real-0000", now=now)
    import_module("shortlist.keys.migrations.0002_forget_hunter_keys").forget(apps, None)
    import_module("shortlist.keys.migrations.0005_remove_pdl").forget(apps, None)
    providers = ApiCredential.objects.values_list("provider", flat=True)
    assert sorted(providers) == ["exa", "gemini"]


def test_rotation_re_encrypts_keys_and_phone_numbers(user: User, settings: Any) -> None:
    old = settings.FIELD_ENCRYPTION_KEYS
    services.save(user, "exa", KEY, now=timezone.now())
    profile = get_profile(user)
    profile.phone = "+91 98765 43210"
    profile.save()
    new = Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = f"{new},{old}"
    out = StringIO()
    call_command("rotate_encryption", stdout=out)
    assert "Re-encrypted 1 API keys and 1 phone numbers." in out.getvalue()
    settings.FIELD_ENCRYPTION_KEYS = new  # the old key is gone
    credential = ApiCredential.objects.get(user=user)
    assert crypto.decrypt(credential.ciphertext) == KEY
    profile.refresh_from_db()
    assert profile.phone == "+91 98765 43210"


def test_in_a_request_the_key_and_counts_are_read_once_and_never_stale(
    rf: RequestFactory, user: User
) -> None:
    """The job page reads the key row and today's counts once (common/request_cache).
    Saving, marking or removing a key and counting a use show at once all the same."""
    seen: dict[str, Any] = {}

    def view(request: HttpRequest) -> HttpResponse:
        now = timezone.now()
        with CaptureQueriesContext(connection) as reads:
            assert services.get(user, "exa") is None and services.get(user, "exa") is None
            assert ratelimit.left(user, ratelimit.EMAIL_SEARCHES, now) == 10
            assert ratelimit.left(user, ratelimit.EMAIL_SEARCHES, now) == 10
        seen["reads"] = len(reads.captured_queries)
        credential = services.save(user, "exa", "k" * 32, now=now)
        saved = services.get(user, "exa")
        assert saved is not None and saved.pk == credential.pk
        services.mark(credential, ApiCredential.Status.INVALID)
        marked = services.get(user, "exa")
        assert marked is not None and marked.status == ApiCredential.Status.INVALID
        assert services.remove(user, "exa") and services.get(user, "exa") is None
        assert ratelimit.hit(user, ratelimit.EMAIL_SEARCHES, now)
        assert ratelimit.left(user, ratelimit.EMAIL_SEARCHES, now) == 9
        ratelimit.refund(user, ratelimit.EMAIL_SEARCHES, now)
        assert ratelimit.left(user, ratelimit.EMAIL_SEARCHES, now) == 10
        return HttpResponse("ok")

    assert request_cache.RequestCacheMiddleware(view)(rf.get("/")).status_code == 200
    assert seen["reads"] == 2  # one for the key, one for the count
