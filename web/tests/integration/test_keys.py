"""Keys (spec 3.12): the guided PDL screen, the instant test, encryption at rest,
deleting, rate limits, rotation, credit counts and who can see what. PDL is mocked with
respx. Needs Postgres (CI)."""

import json
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import respx
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import crypto, ratelimit
from shortlist.keys import services
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.keys.views import TOO_MANY_CHECKS
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "pdl"
COMPANY = "https://api.peopledatalabs.com/v5/company/clean"
SCHOOL = "https://api.peopledatalabs.com/v5/school/clean"
KEY = "pdl-test-key-not-real-1234abcd"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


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
    response = client.get("/keys/pdl")
    assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_only_known_providers_have_a_screen(signed_in: Client) -> None:
    assert signed_in.get("/keys/pdl").status_code == 200
    assert signed_in.get("/keys/nope").status_code == 404
    assert signed_in.get("/keys/hunter").status_code == 404  # gone (delta 2026-12-08)
    assert signed_in.get("/keys/gemini").status_code == 200  # Block 9
    assert signed_in.get("/keys/exa").status_code == 200  # delta 2026-12-08
    assert signed_in.get("/keys/reoon").status_code == 404  # removed (delta 2026-12-08)


EXA_SEARCH = "https://api.exa.ai/search"
EXA_KEY = "exa-test-key-not-real-wxyz"


def test_an_exa_key_is_tested_with_one_small_search(signed_in: Client, user: User) -> None:
    page = signed_in.get("/keys/exa").content.decode()
    assert "It runs one small search, about $0.004 of your free Exa credit." in page
    with respx.mock:
        route = respx.post(EXA_SEARCH).respond(
            json={"results": [], "costDollars": {"total": 0.004}}
        )
        response = signed_in.post("/keys/exa", {"key": EXA_KEY}, follow=True)
    request = route.calls.last.request
    assert request.headers["x-api-key"] == EXA_KEY
    assert json.loads(request.content)["type"] == "lite"
    assert json.loads(request.content)["numResults"] == 1
    credential = ApiCredential.objects.get(user=user, provider="exa")
    assert credential.status == "ok" and credential.last4 == "wxyz"
    assert "✓ Connected to Exa." in response.content.decode()


@pytest.mark.parametrize(
    ("status", "says"),
    [(401, "Exa didn&#x27;t accept this key."), (402, "its credit is used up for this month")],
)
def test_an_exa_key_exa_refuses_is_not_saved(
    signed_in: Client, user: User, status: int, says: str
) -> None:
    with respx.mock:
        respx.post(EXA_SEARCH).respond(status, json={"error": "no"})
        page = signed_in.post("/keys/exa", {"key": EXA_KEY}).content.decode()
    assert says in page and EXA_KEY not in page
    assert not ApiCredential.objects.filter(user=user).exists()


def test_hunter_keys_saved_before_are_forgotten(user: User) -> None:
    from importlib import import_module

    from django.apps import apps

    services.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
    services.save(
        user, "hunter", "hunter-test-key-not-real-0000", credits_left=None, now=timezone.now()
    )
    import_module("shortlist.keys.migrations.0002_forget_hunter_keys").forget(apps, None)
    assert list(ApiCredential.objects.values_list("provider", flat=True)) == ["pdl"]


def test_the_pdl_screen_has_the_four_steps(signed_in: Client) -> None:
    page = signed_in.get("/keys/pdl").content.decode()
    for text in (
        "Open People Data Labs ↗",
        "https://www.peopledatalabs.com/signup",
        "2. Find your key",
        "pdl-1-sign-up.svg",
        "3. Paste it here",
        'type="password"',
        "4. We test it",
        "doesn&#x27;t accept personal ones like Gmail",
        "Stuck?",
    ):
        assert text in page, text


def test_a_working_key_is_tested_encrypted_and_saved(signed_in: Client, user: User) -> None:
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(college_name="EIT Ranchi")
    with respx.mock:
        check = respx.get(COMPANY).respond(
            json=fixture("company_clean.json"), headers={"x-totallimit-remaining": "95"}
        )
        school = respx.get(SCHOOL).respond(json=fixture("school_clean.json"))
        response = signed_in.post("/keys/pdl", {"key": f"  {KEY}\n"}, follow=True)
    assert check.calls.last.request.headers["X-Api-Key"] == KEY
    assert school.calls.last.request.url.params["name"] == "EIT Ranchi"
    credential = ApiCredential.objects.get(user=user, provider="pdl")
    assert KEY not in credential.ciphertext and crypto.decrypt(credential.ciphertext) == KEY
    assert (credential.last4, credential.status, credential.credits_left) == ("abcd", "ok", 95)
    assert list(SecurityEvent.objects.filter(user=user).values_list("type", flat=True)) == [
        "key_added"
    ]
    page = response.content.decode()
    assert "✓ Connected to People Data Labs. You have 95 credits left this month." in page
    assert "abcd" in page and KEY not in page
    profile.refresh_from_db()
    assert profile.college_canonical == "example institute of technology"
    assert profile.college_linkedin_url == (
        "https://www.linkedin.com/school/example-institute-fixture"
    )


def test_a_refused_key_is_not_saved(signed_in: Client, user: User) -> None:
    with respx.mock:
        respx.get(COMPANY).respond(401, json=fixture("error_401.json"))
        response = signed_in.post("/keys/pdl", {"key": KEY})
    page = response.content.decode()
    assert response.status_code == 200 and "PDL didn&#x27;t accept this key." in page
    assert KEY not in page
    assert not ApiCredential.objects.filter(user=user).exists()
    assert not SecurityEvent.objects.filter(user=user).exists()


def test_a_badly_pasted_key_never_reaches_pdl(signed_in: Client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(COMPANY).respond(json=fixture("company_clean.json"))
        response = signed_in.post("/keys/pdl", {"key": "abc def ghi"})
    assert not route.called and "space or line break" in response.content.decode()


def test_key_checks_are_limited_to_ten_an_hour(signed_in: Client, user: User) -> None:
    for _ in range(ratelimit.KEY_VALIDATIONS.max_hits):
        ratelimit.hit(user, ratelimit.KEY_VALIDATIONS)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(COMPANY).respond(json=fixture("company_clean.json"))
        response = signed_in.post("/keys/pdl", {"key": KEY})
    assert not route.called
    assert TOO_MANY_CHECKS.replace("'", "&#x27;") in response.content.decode()


def test_deleting_a_key(signed_in: Client, user: User) -> None:
    services.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
    response = signed_in.post("/keys/pdl", {"action": "delete"}, follow=True)
    assert not ApiCredential.objects.filter(user=user).exists()
    assert "Your People Data Labs key is deleted from Shortlist." in response.content.decode()
    assert list(
        SecurityEvent.objects.filter(user=user)
        .order_by("created_at")
        .values_list("type", flat=True)
    ) == ["key_added", "key_removed"]


def test_after_saving_the_user_goes_back_where_they_came_from(signed_in: Client) -> None:
    back = f"/jobs/{uuid4()}#referrers"
    with respx.mock:
        respx.get(COMPANY).respond(json=fixture("company_clean.json"))
        response = signed_in.post("/keys/pdl", {"key": KEY, "next": back})
        assert response["Location"] == back
        elsewhere = signed_in.post("/keys/pdl", {"key": KEY, "next": "https://evil.example/"})
        assert elsewhere["Location"] == "/keys/pdl"


def test_nobody_sees_another_users_key(client: Client, user: User, other: User) -> None:
    services.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
    client.force_login(other)
    # The last 4 as the pages show them. A bare "abcd" can turn up by chance inside the
    # page's random tokens, which made this test fail now and then.
    last4 = '<span class="font-mono">abcd</span>'
    page = client.get("/keys/pdl").content.decode()
    assert "Key ending" not in page and last4 not in page and KEY not in page
    settings_page = client.get("/settings").content.decode()
    assert "not added" in settings_page and "key ending" not in settings_page
    assert last4 not in settings_page and KEY not in settings_page


def test_settings_lists_the_keys_by_their_last_four(signed_in: Client, user: User) -> None:
    services.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
    page = signed_in.get("/settings").content.decode()
    assert "✓ connected, key ending" in page and "abcd" in page and KEY not in page


def test_credits_add_up_per_month(user: User) -> None:
    december = datetime(2026, 12, 7, tzinfo=UTC)
    services.add_usage(user.pk, "pdl", 3, december)
    services.add_usage(user.pk, "pdl", 2, december)
    services.add_usage(user.pk, "pdl", 0, december)
    assert services.used(user.pk, "pdl", december) == 5
    assert services.used(user.pk, "pdl", datetime(2027, 1, 1, tzinfo=UTC)) == 0
    credential = services.save(user, "pdl", KEY, credits_left=None, now=december)
    # PDL hasn't said how many are left, so we count our own use.
    assert services.credits_left(credential, monthly=100, now=december) == 95


def test_rotation_re_encrypts_keys_and_phone_numbers(user: User, settings: Any) -> None:
    old = settings.FIELD_ENCRYPTION_KEYS
    services.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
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
