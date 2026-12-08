"""Checking addresses with the company's mail server through Reoon (delta 2026-12-08):
"Check it with the mail server" under an address, "Ask the mail server how its addresses
look", Shortlist's free checks then the user's own Reoon key, and the Reoon key page.
Reoon is mocked with respx; the lookup's public sources with a fake. Needs Postgres (CI)."""

import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.emails import checks, finder, reoon
from shortlist.emails.models import CompanyMail, EmailContact
from shortlist.jobs.models import Job
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch

from .test_emails import DOMAIN, FOUND, ONE_ADDRESS, FakeLookup, for_people, people
from .test_referrers import job_for

pytestmark = pytest.mark.django_db

SHORTLIST_KEY = "reoon-shortlist-key-not-real"
OWN_KEY = "reoon-own-key-not-real-5678"


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.checks@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.checks@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture
def lookup(monkeypatch: pytest.MonkeyPatch) -> FakeLookup:
    fake = FakeLookup(FOUND)
    monkeypatch.setattr(finder, "discover", fake)
    return fake


@pytest.fixture(autouse=True)
def reoon_key(settings: Any) -> None:
    settings.EXA_API_KEY = ""
    settings.REOON_API_KEY = SHORTLIST_KEY
    settings.REOON_DAILY_CHECKS = 20


class FakeReoon:
    """Answers each check by the address asked about, and records who asked with which key."""

    def __init__(self, answers: dict[str, str] | None = None, *, default: str = "invalid",
                 fail: int | None = None) -> None:  # fmt: skip
        self.answers = answers or {}
        self.default = default
        self.fail = fail
        self.asked: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        query = parse_qs(urlsplit(str(request.url)).query)
        email, key = query["email"][0], query["key"][0]
        assert query["mode"] == ["power"]
        self.asked.append((email, key))
        if self.fail:
            reason = "Invalid API key." if self.fail == 401 else "Not enough credits."
            return httpx.Response(self.fail, json={"status": "error", "reason": reason})
        status = self.answers.get(email, self.default)
        return httpx.Response(
            200, json={"email": email, "status": status, "is_catch_all": status == "catch_all"}
        )


def check(client: Client, job: Job, contact: EmailContact, fake: FakeReoon) -> str:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(reoon.VERIFY_URL).mock(side_effect=fake)
        response = client.post(
            f"/jobs/{job.id}/emails/{contact.id}/check", {"card": "referrers", "page": "1"}
        )
    assert response.status_code == 200
    return response.content.decode()


def ask_format(client: Client, job: Job, fake: FakeReoon) -> str:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(reoon.VERIFY_URL).mock(side_effect=fake)
        response = client.post(f"/jobs/{job.id}/referrers/email-format", {"page": "1"})
    assert response.status_code == 200
    return response.content.decode()


def likely(client: Client, user: User, lookup: FakeLookup) -> tuple[Job, EmailContact]:
    """People on the card, each with a likely address from the public pattern."""
    job, meera, _ = people(client, user)
    for_people(client, job)
    return job, EmailContact.objects.get(user=user, job=job, candidate=meera)


def card(client: Client, job: Job) -> str:
    return client.get(f"/jobs/{job.id}/referrers").content.decode()


# --- Check one address ---


def test_check_a_likely_address_on_shortlists_free_checks(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera = likely(signed_in, user, lookup)
    assert meera.email == f"meera.iyer@{DOMAIN}" and meera.source == "likely"
    page = card(signed_in, job)
    assert "Check it with the mail server" in page and "Free · 5 left today" in page
    fake = FakeReoon({meera.email: "safe"})
    page = check(signed_in, job, meera, fake)
    assert fake.asked == [(meera.email, SHORTLIST_KEY)]
    assert escape(f"{DOMAIN}'s mail server says {meera.email} exists.") in page
    assert "Verified" in page and "Free · 4 left today" in page
    meera.refresh_from_db()
    assert (meera.verification, meera.checked) == ("valid", "safe") and meera.checked_at
    row = ReferrerSearch.objects.get(user=user, job=job, steps__kind=checks.CHECKED)
    assert row.provider == "reoon" and row.credits_used == 1
    assert row.steps == {"kind": "email_check", "statuses": ["safe"]}  # never the address
    # A likely address the server accepts confirms the company's form.
    assert CompanyMail.objects.get(domain=DOMAIN).server_form == "first.last"
    # Checking again costs nothing.
    again = check(signed_in, job, meera, fake)
    assert escape(checks.ALREADY) in again and len(fake.asked) == 1


def test_an_address_that_doesnt_exist_says_so(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera = likely(signed_in, user, lookup)
    page = check(signed_in, job, meera, FakeReoon({meera.email: "invalid"}))
    assert "Doesn't exist" in page and "Don&#x27;t send to it" in page
    meera.refresh_from_db()
    assert meera.verification == "invalid"
    assert CompanyMail.objects.get(domain=DOMAIN).server_form == ""


def test_a_catch_all_domain_is_remembered_so_no_credit_is_spent_again(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera = likely(signed_in, user, lookup)
    fake = FakeReoon(default="catch_all")
    page = check(signed_in, job, meera, fake)
    assert "accepts every address" in page
    assert CompanyMail.objects.get(domain=DOMAIN).catch_all
    assert "Check it with the mail server" not in page  # nobody else's is offered
    rohan = EmailContact.objects.filter(user=user, job=job, source="likely").exclude(pk=meera.pk)
    someone = rohan.first()
    assert someone is not None
    page = check(signed_in, job, someone, fake)
    assert len(fake.asked) == 1 and "accepts every address" in page


def test_after_the_free_checks_your_own_reoon_key_keeps_going(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera = likely(signed_in, user, lookup)
    for _ in range(ratelimit.EMAIL_CHECKS.max_hits):
        ratelimit.hit(user, ratelimit.EMAIL_CHECKS)
    page = card(signed_in, job)
    assert "disabled>Check it with the mail server" in page
    assert "add your free Reoon key</a> to keep checking" in page and "/keys/reoon?next=" in page
    fake = FakeReoon({meera.email: "safe"})
    assert escape(checks.DAILY) in check(signed_in, job, meera, fake) and not fake.asked
    keys.save(user, "reoon", OWN_KEY, credits_left=None, now=timezone.now())
    assert "Uses your Reoon key" in card(signed_in, job)
    page = check(signed_in, job, meera, fake)
    assert fake.asked == [(meera.email, OWN_KEY)] and checks.USED_OWN in page
    row = ReferrerSearch.objects.get(user=user, job=job, steps__kind=checks.CHECKED)
    assert row.provider == "reoon_own"
    assert checks.spent_today(timezone.now()) == 0  # not on Shortlist's checks


def test_shortlists_checks_for_the_day_are_shared(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.REOON_DAILY_CHECKS = 1
    job, meera = likely(signed_in, user, lookup)
    fake = FakeReoon(default="safe")
    check(signed_in, job, meera, fake)
    rohan = EmailContact.objects.filter(user=user, job=job, source="likely", checked="").first()
    assert rohan is not None
    page = check(signed_in, job, rohan, fake)
    assert escape(checks.NONE_TODAY) in page and len(fake.asked) == 1
    assert ratelimit.left(user, ratelimit.EMAIL_CHECKS) == 4  # not counted


def test_reoon_out_of_credit_on_shortlists_key_stops_it_for_today(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera = likely(signed_in, user, lookup)
    page = check(signed_in, job, meera, FakeReoon(fail=402))
    assert escape(checks.NONE_TODAY) in page
    assert not checks.budget_left(timezone.now())
    assert "No free checks left today" in card(signed_in, job)


def test_without_shortlists_key_you_can_still_use_your_own(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.REOON_API_KEY = ""
    job, meera = likely(signed_in, user, lookup)
    page = card(signed_in, job)
    assert "add your free Reoon key</a> to check addresses" in page
    assert "No free checks left today" not in page
    fake = FakeReoon({meera.email: "safe"})
    assert escape(checks.NEEDS_KEY) in check(signed_in, job, meera, fake) and not fake.asked
    keys.save(user, "reoon", OWN_KEY, credits_left=None, now=timezone.now())
    check(signed_in, job, meera, fake)
    assert fake.asked == [(meera.email, OWN_KEY)]


def test_an_own_key_reoon_refuses_is_set_aside(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.REOON_API_KEY = ""
    job, meera = likely(signed_in, user, lookup)
    keys.save(user, "reoon", OWN_KEY, credits_left=None, now=timezone.now())
    page = check(signed_in, job, meera, FakeReoon(fail=401))
    assert escape(checks.OWN_REFUSED) in page
    assert ApiCredential.objects.get(user=user, provider="reoon").status == "invalid"
    meera.refresh_from_db()
    assert meera.checked == "" and meera.verification == "unknown"


def test_nobody_checks_another_users_address(
    client: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    client.force_login(user)
    job, meera = likely(client, user, lookup)
    client.force_login(other)
    response = client.post(f"/jobs/{job.id}/emails/{meera.id}/check", {"card": "referrers"})
    assert response.status_code == 404  # not their job


def test_check_actions_need_sign_in_and_post(client: Client, user: User) -> None:
    job = job_for(user)
    urls = (f"/jobs/{job.id}/emails/{uuid.uuid4()}/check", f"/jobs/{job.id}/referrers/email-format")
    for url in urls:
        response = client.post(url)
        assert response.status_code == 302 and response["Location"].startswith("/accounts/login")
        client.force_login(user)
        assert client.get(url).status_code == 405
        client.logout()


# --- Ask the mail server how the company's addresses look ---


def no_pattern(
    client: Client, user: User, lookup: FakeLookup
) -> tuple[Job, list[ReferrerCandidate]]:
    lookup.found = ONE_ADDRESS  # one public address: no pattern
    job, _, _ = people(client, user)
    for_people(client, job)
    shown = list(ReferrerCandidate.objects.filter(user=user, job=job))
    assert not EmailContact.objects.filter(user=user, candidate__isnull=False).exists()
    return job, shown


def flast(people: list[ReferrerCandidate]) -> set[str]:
    return {finder.Pattern("flast", 0, 0).address(c.full_name, DOMAIN) for c in people}


def test_asking_the_mail_server_gives_everyone_the_form_it_accepts(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, shown = no_pattern(signed_in, user, lookup)
    page = card(signed_in, job)
    assert f"Ask {DOMAIN}'s mail server how its addresses look" in page
    fake = FakeReoon(dict.fromkeys(flast(shown), "safe"))
    page = ask_format(signed_in, job, fake)
    assert len(fake.asked) == 3 and {k for _, k in fake.asked} == {SHORTLIST_KEY}
    tried = [e for e, _ in fake.asked]
    assert len({e.split("@")[0].split(".")[0][:1] for e in tried}) == 1  # one person's name
    assert "addresses there look like initial + lastname@" in page
    mail = CompanyMail.objects.get(domain=DOMAIN)
    assert mail.server_form == "flast"
    given = EmailContact.objects.filter(user=user, job=job, source="likely")
    assert given.count() >= 2 and {c.email for c in given} <= flast(shown)
    assert all("mail server accepted an address like" in c.basis for c in given)
    accepted = given.get(email__in=[e for e in tried if e in flast(shown)])
    assert accepted.verification == "valid" and accepted.checked == "safe"
    row = ReferrerSearch.objects.get(user=user, job=job, steps__kind=checks.CHECKED)
    assert row.credits_used == 3 and row.provider == "reoon"
    assert f"Ask {DOMAIN}" not in card(signed_in, job)  # asked once per domain


def test_a_mail_server_that_accepts_every_form_cant_tell(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, _ = no_pattern(signed_in, user, lookup)
    page = ask_format(signed_in, job, FakeReoon(default="catch_all"))
    assert "accepts every address, so it can&#x27;t tell which form is real" in page
    assert CompanyMail.objects.get(domain=DOMAIN).catch_all
    assert not EmailContact.objects.filter(user=user, candidate__isnull=False).exists()


def test_when_no_form_exists_it_isnt_asked_again(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, _ = no_pattern(signed_in, user, lookup)
    fake = FakeReoon(default="invalid")
    page = ask_format(signed_in, job, fake)
    assert "didn&#x27;t accept" in page and len(fake.asked) == 3
    assert CompanyMail.objects.get(domain=DOMAIN).server_form == checks.NONE
    again = ask_format(signed_in, job, fake)
    assert "was asked already" in again and len(fake.asked) == 3


def test_asking_needs_three_free_checks_or_your_own_key(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.REOON_DAILY_CHECKS = 2  # fewer than the 3 forms
    job, _ = no_pattern(signed_in, user, lookup)
    assert "No free checks left today" in card(signed_in, job)
    fake = FakeReoon(default="invalid")
    assert escape(checks.NONE_TODAY) in ask_format(signed_in, job, fake) and not fake.asked
    keys.save(user, "reoon", OWN_KEY, credits_left=None, now=timezone.now())
    ask_format(signed_in, job, fake)
    assert len(fake.asked) == 3 and {k for _, k in fake.asked} == {OWN_KEY}


# --- The Reoon key page ---


def test_a_reoon_key_is_tested_with_its_balance(signed_in: Client, user: User) -> None:
    page = signed_in.get("/keys/reoon").content.decode()
    assert "It only asks Reoon how many checks your key has left, so it uses none." in page
    answer = {
        "api_status": "active",
        "remaining_daily_credits": 20,
        "remaining_instant_credits": 100,
        "status": "success",
    }
    with respx.mock:
        route = respx.get(reoon.BALANCE_URL).respond(json=answer)
        response = signed_in.post("/keys/reoon", {"key": OWN_KEY}, follow=True)
    assert parse_qs(urlsplit(str(route.calls.last.request.url)).query) == {"key": [OWN_KEY]}
    credential = ApiCredential.objects.get(user=user, provider="reoon")
    assert credential.status == "ok" and credential.last4 == "5678"
    assert "✓ Connected to Reoon." in response.content.decode()


@pytest.mark.parametrize(
    ("status", "answer", "says"),
    [
        (401, {"status": "error", "reason": "Invalid API key."}, "Reoon didn&#x27;t accept"),
        (200, {"status": "success", "api_status": "inactive"}, "isn&#x27;t active"),
        (503, {}, "Reoon didn&#x27;t answer"),
    ],
)
def test_a_reoon_key_that_doesnt_work_is_not_saved(
    signed_in: Client, user: User, status: int, answer: dict[str, str], says: str
) -> None:
    with respx.mock:
        respx.get(reoon.BALANCE_URL).respond(status, json=answer)
        page = signed_in.post("/keys/reoon", {"key": OWN_KEY}).content.decode()
    assert says in page and OWN_KEY not in page
    assert not ApiCredential.objects.filter(user=user).exists()
