"""Emails with Hunter (spec 3.10): the guided key screen, Find email on a person, Find
HR emails, checking an address, the cold email to each person with Open in Gmail,
credits, failures and who can see what. Hunter and the AI service are mocked with
respx. Needs Postgres (CI)."""

import html
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.common import crypto
from shortlist.emails import hunter, services
from shortlist.emails.models import EmailContact
from shortlist.emails.views import DRAFTS_FAILED
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.keys.validators import HUNTER_REFUSED
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate

from .test_jobs import AI
from .test_referrers import FULL, MEERA, ROHAN, FakePDL, find, job_for, with_key

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "hunter"
HUNTER = "https://api.hunter.io/v2"
HKEY = "hunter-test-key-not-real-9876wxyz"
MEERA_EMAIL = "meera.iyer@northwind.example"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def account(left: int) -> dict[str, Any]:
    body = fixture("account.json")
    for pool in ("credits", "searches"):
        body["data"]["requests"][pool]["remaining"] = left
    return body


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hunter, "RETRY_WAIT_S", 0)


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.emails@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.emails@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def with_hunter(user: User, left: int = 47) -> None:
    keys.save(user, "hunter", HKEY, credits_left=left, now=timezone.now())


def people(client: Client, user: User) -> tuple[Job, ReferrerCandidate, ReferrerCandidate]:
    """A job with referrers found through PDL (Block 6)."""
    job = job_for(user)
    with_key(user)
    find(client, job, FakePDL(FULL))
    meera = ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA["id"])
    rohan = ReferrerCandidate.objects.get(user=user, provider_person_id=ROHAN["id"])
    return job, meera, rohan


def find_email(
    client: Client, job: Job, person: ReferrerCandidate, reply: httpx.Response, left: int = 46
) -> tuple[str, respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{HUNTER}/email-finder").mock(return_value=reply)
        mock.get(f"{HUNTER}/account").respond(json=account(left))
        page = client.post(f"/jobs/{job.id}/referrers/{person.id}/email").content.decode()
    return page, route


def found(name: str = "email_finder.json") -> httpx.Response:
    return httpx.Response(200, json=fixture(name))


def find_hr(client: Client, job: Job, left: int = 44) -> tuple[str, respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{HUNTER}/domain-search").respond(json=fixture("domain_search.json"))
        mock.get(f"{HUNTER}/account").respond(json=account(left))
        page = client.post(f"/jobs/{job.id}/emails/hr").content.decode()
    return page, route


def gmail_links(page: str) -> list[dict[str, list[str]]]:
    hrefs = re.findall(r'href="(https://mail\.google\.com/mail/[^"]+)"', page)
    return [parse_qs(urlsplit(html.unescape(h)).query) for h in hrefs]


def _messages(request: httpx.Request) -> httpx.Response:
    """The AI service: each person gets the messages asked for, greeting them by name."""
    out = []
    for p in json.loads(request.content)["people"]:
        name = p["first_name"] or "there"
        item: dict[str, Any] = {"id": p["id"]}
        if "connection_note" in p["kinds"]:
            item["connection_note"] = {
                "body": f"Hi {name}, I've applied.",
                "char_count": 20,
                "char_limit": 200,
                "premium": False,
                "shortened": [],
            }
        if "referral_request" in p["kinds"]:
            item["referral_request"] = {"body": f"Hi {name}, please refer me."}
        if "cold_email" in p["kinds"]:
            item["cold_email"] = {
                "subject": "Backend Engineer application — Asha Verma",
                "body": f"Hi {name},\n\nI've applied for the Backend Engineer role.",
                "word_count": 12,
                "max_words": 120,
                "shortened": [],
                "why_me": False,
            }
        out.append(item)
    return httpx.Response(200, json={"notes": out})


# --- The Hunter key screen ---


def test_the_hunter_key_screen(signed_in: Client, user: User) -> None:
    page = signed_in.get("/keys/hunter").content.decode()
    for text in (
        "Open Hunter ↗",
        "https://hunter.io/users/sign_up",
        "https://hunter.io/api-keys",
        "hunter-1-sign-up.svg",
        'type="password"',
        "50 credits a month",
        "Stuck?",
    ):
        assert text in page, text
    with respx.mock:
        check = respx.get(f"{HUNTER}/account").respond(json=fixture("account.json"))
        response = signed_in.post("/keys/hunter", {"key": f" {HKEY} "}, follow=True)
    assert check.calls.last.request.headers["X-API-KEY"] == HKEY
    assert HKEY not in str(check.calls.last.request.url)
    page = response.content.decode()
    assert "✓ Connected to Hunter. You have 47 credits left this month." in page
    assert HKEY not in page
    credential = ApiCredential.objects.get(user=user, provider="hunter")
    assert crypto.decrypt(credential.ciphertext) == HKEY and HKEY not in credential.ciphertext
    assert (credential.last4, credential.credits_left) == ("wxyz", 47)
    settings_page = signed_in.get("/settings").content.decode()
    assert "Hunter" in settings_page and "wxyz" in settings_page


def test_a_refused_hunter_key_is_not_saved(signed_in: Client, user: User) -> None:
    with respx.mock:
        respx.get(f"{HUNTER}/account").respond(401, json=fixture("error_401.json"))
        page = signed_in.post("/keys/hunter", {"key": HKEY}).content.decode()
    assert escape(HUNTER_REFUSED) in page and HKEY not in page
    assert not ApiCredential.objects.filter(user=user, provider="hunter").exists()


# --- Find email on a person ---


def test_find_email_on_a_person(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    page, route = find_email(signed_in, job, meera, found())
    request = route.calls.last.request
    assert request.headers["X-API-KEY"] == HKEY
    assert dict(request.url.params) == {
        "first_name": "Meera",
        "last_name": "Iyer",
        "domain": "northwind.example",
    }
    assert MEERA_EMAIL in page and "91% sure" in page and "Verified" in page
    assert escape("Found Meera's email. Used 1 credit; 46 left this month.") in page
    contact = EmailContact.objects.get(user=user, job=job)
    assert (contact.candidate_id, contact.source, contact.full_name, contact.position) == (
        meera.id,
        "hunter_finder",
        "Meera Iyer",
        "Engineering Manager",
    )
    assert (contact.confidence, contact.verification) == (91, "valid")
    assert keys.used(user.pk, "hunter", timezone.now()) == 1
    assert ApiCredential.objects.get(user=user, provider="hunter").credits_left == 46
    assert "Writing a note for each person" in page  # her email is written next
    # Asking again costs nothing.
    again, route = find_email(signed_in, job, meera, found())
    assert not route.called and MEERA_EMAIL in again
    assert keys.used(user.pk, "hunter", timezone.now()) == 1


def test_nothing_found_costs_nothing(signed_in: Client, user: User) -> None:
    job, _, rohan = people(signed_in, user)
    with_hunter(user)
    page, route = find_email(signed_in, job, rohan, found("email_finder_none.json"))
    assert route.called
    assert (
        escape("Hunter has no email for Rohan Das at Northwind Labs. That used no credits.") in page
    )
    assert not EmailContact.objects.filter(user=user).exists()
    assert keys.used(user.pk, "hunter", timezone.now()) == 0


def test_a_person_without_a_last_name_isnt_looked_up(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    ReferrerCandidate.objects.filter(pk=meera.pk).update(full_name="Meera")
    page, route = find_email(signed_in, job, meera, found())
    assert not route.called and escape(services.NO_NAME.format(name="Meera")) in page


def test_the_email_to_a_person_opens_in_gmail(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    find_email(signed_in, job, meera, found())
    with respx.mock:
        route = respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        page = signed_in.post(f"/jobs/{job.id}/referrers/notes").content.decode()
    sent = route.calls.last.request.content.decode()
    kinds = {p["id"]: p["kinds"] for p in json.loads(sent)["people"]}
    assert kinds[str(meera.id)] == ["connection_note", "referral_request", "cold_email"]
    assert sum("cold_email" in k for k in kinds.values()) == 1
    assert MEERA_EMAIL not in sent  # the address never goes to the AI service
    assert "Email to Meera: check it, then open it in Gmail" in page
    (link,) = gmail_links(page)
    assert link["to"] == [MEERA_EMAIL]
    assert link["su"] == ["Backend Engineer application — Asha Verma"]
    assert link["body"][0].startswith("Hi Meera,")
    contact = EmailContact.objects.get(user=user, job=job)
    draft = OutreachDraft.objects.get(user=user, kind="cold_email", run__isnull=True)
    assert draft.candidate_id == meera.id and draft.meta["email_contact_id"] == str(contact.id)
    # Up to date now: the card doesn't ask again.
    assert "Writing a note" not in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()


# --- Find HR emails ---


def test_find_hr_emails(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    page, route = find_hr(signed_in, job)
    assert dict(route.calls.last.request.url.params) == {
        "department": "hr",
        "type": "personal",
        "limit": "3",
        "company": "Northwind Labs",  # no PDL search, so no domain yet
    }
    assert (
        escape("Found 3 HR emails at Northwind Labs. Used 3 credits; 44 left this month.") in page
    )
    # Most likely addresses first.
    assert page.index("Priya Nair") < page.index("Karan Shah") < page.index("Neha Gupta")
    assert "HR Manager" in page and "Writing an email to each one" in page
    contacts = EmailContact.objects.filter(user=user, job=job)
    assert contacts.count() == 3
    assert all(c.source == "hunter_domain" and c.candidate_id is None for c in contacts)
    assert keys.used(user.pk, "hunter", timezone.now()) == 3
    # Asking again costs nothing.
    _, route = find_hr(signed_in, job)
    assert not route.called and keys.used(user.pk, "hunter", timezone.now()) == 3


def test_hr_search_uses_pdls_domain_and_never_more_than_the_credits_left(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    Job.objects.filter(pk=job.pk).update(company_domain="northwind.example")
    with_hunter(user, left=2)
    _, route = find_hr(signed_in, job, left=0)
    params = route.calls.last.request.url.params
    assert (params["domain"], params["limit"]) == ("northwind.example", "2")
    assert "company" not in params


def test_each_hr_person_gets_their_own_email(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    find_hr(signed_in, job)
    with respx.mock:
        route = respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        page = signed_in.post(f"/jobs/{job.id}/emails/drafts").content.decode()
    sent = json.loads(route.calls.last.request.content)["people"]
    assert all(p["kinds"] == ["cold_email"] for p in sent)
    assert sorted(p["first_name"] for p in sent) == ["Karan", "Neha", "Priya"]
    assert "@" not in route.calls.last.request.content.decode()
    links = gmail_links(page)
    assert sorted(link["to"][0] for link in links) == [
        "karan.shah@northwind.example",
        "neha.gupta@northwind.example",
        "priya.nair@northwind.example",
    ]
    priya = next(link for link in links if link["to"] == ["priya.nair@northwind.example"])
    assert priya["body"][0].startswith("Hi Priya,")
    assert "Writing an email to each one" not in page


def test_failed_hr_emails_offer_no_loop(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    find_hr(signed_in, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").respond(503)
        page = signed_in.post(f"/jobs/{job.id}/emails/drafts").content.decode()
    assert escape(DRAFTS_FAILED) in page and 'hx-trigger="load"' not in page


def test_new_templates_make_new_emails(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    find_hr(signed_in, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        signed_in.post(f"/jobs/{job.id}/emails/drafts")
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(
        templates={"cold_email_body": "Hello {first_name}! {brief}"}
    )
    page = signed_in.get(f"/jobs/{job.id}/emails").content.decode()
    assert "Writing an email to each one" in page


# --- Checking an address ---


def _verify(
    client: Client, job: Job, contact: EmailContact, reply: httpx.Response, card: str
) -> tuple[str, respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{HUNTER}/email-verifier").mock(return_value=reply)
        mock.get(f"{HUNTER}/account").respond(json=account(43))
        page = client.post(
            f"/jobs/{job.id}/emails/{contact.id}/verify", {"card": card}
        ).content.decode()
    return page, route


def test_checking_an_address(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    find_hr(signed_in, job)
    neha = EmailContact.objects.get(user=user, email="neha.gupta@northwind.example")
    assert neha.verification == "unknown"
    page, route = _verify(signed_in, job, neha, found("email_verifier.json"), "emails")
    assert route.calls.last.request.url.params["email"] == "neha.gupta@northwind.example"
    neha.refresh_from_db()
    assert neha.verification == "invalid"
    assert (
        escape("Hunter checked neha.gupta@northwind.example: it doesn't exist. Don't send to it.")
        in page
    )
    assert "the email would bounce" in page and "Email HR at Northwind Labs" in page
    assert keys.used(user.pk, "hunter", timezone.now(), unit=services.VERIFICATIONS) == 1
    # Settled: no second charge.
    page, route = _verify(signed_in, job, neha, found("email_verifier.json"), "emails")
    assert not route.called and escape(services.ALREADY_CHECKED) in page


def test_checking_from_the_referrers_card_shows_that_card(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    finder = fixture("email_finder.json")
    finder["data"]["verification"]["status"] = "accept_all"
    find_email(signed_in, job, meera, httpx.Response(200, json=finder))
    contact = EmailContact.objects.get(user=user, job=job)
    assert contact.verification == "risky"
    body = {"data": {**fixture("email_verifier.json")["data"], "status": "valid"}}
    page, _ = _verify(signed_in, job, contact, httpx.Response(200, json=body), "referrers")
    assert "People who could refer you" in page and "Email HR" not in page
    contact.refresh_from_db()
    assert contact.verification == "valid"


def test_an_unfinished_check_is_free(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_hunter(user)
    find_hr(signed_in, job)
    neha = EmailContact.objects.get(user=user, email="neha.gupta@northwind.example")
    page, _ = _verify(signed_in, job, neha, httpx.Response(202, json={"data": {}}), "emails")
    neha.refresh_from_db()
    assert neha.verification == "unknown"
    assert "couldn&#x27;t finish checking" in page
    assert keys.used(user.pk, "hunter", timezone.now(), unit=services.VERIFICATIONS) == 0


# --- Failures ---


@pytest.mark.parametrize(
    ("status", "body", "kind", "key_status"),
    [
        (401, "error_401.json", hunter.INVALID, "invalid"),
        (429, "error_429.json", hunter.OUT_OF_CREDITS, "quota_exhausted"),
        (403, "error_403.json", hunter.BUSY, "ok"),
        (451, "error_451.json", hunter.CLAIMED, "ok"),
    ],
)
def test_hunter_errors_on_find_email(
    signed_in: Client, user: User, status: int, body: str, kind: str, key_status: str
) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    reply = httpx.Response(status, json=fixture(body))
    page, route = find_email(signed_in, job, meera, reply)
    assert route.call_count == (2 if status == 403 else 1)  # the rate limit is retried once
    assert escape(hunter.MESSAGES[kind]) in page
    credential = ApiCredential.objects.get(user=user, provider="hunter")
    assert credential.status == key_status
    assert not EmailContact.objects.filter(user=user).exists()
    if kind == hunter.INVALID:
        assert "Hunter stopped accepting your key." in page
    if kind == hunter.OUT_OF_CREDITS:
        assert credential.credits_left == 0
        assert "0 left this month" in page


def test_used_up_credits_come_back_next_month(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user)
    find_email(signed_in, job, meera, httpx.Response(429, json=fixture("error_429.json")))
    assert "Your credits are used up" in signed_in.get("/keys/hunter").content.decode()
    # A month later Hunter's allowance is back: the lookup goes through and the key
    # page stops saying "used up".
    credential = ApiCredential.objects.get(user=user, provider="hunter")
    assert credential.credits_checked_at is not None
    last_month = credential.credits_checked_at - timedelta(days=40)
    ApiCredential.objects.filter(pk=credential.pk).update(credits_checked_at=last_month)
    page, route = find_email(signed_in, job, meera, found())
    assert route.called and MEERA_EMAIL in page
    assert ApiCredential.objects.get(pk=credential.pk).status == "ok"
    key_page = signed_in.get("/keys/hunter").content.decode()
    assert "✓ Connected" in key_page and "used up" not in key_page


def test_without_hunters_count_ours_goes_down(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    with_hunter(user, left=47)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{HUNTER}/email-finder").mock(return_value=found())
        mock.get(f"{HUNTER}/account").respond(500)
        page = signed_in.post(f"/jobs/{job.id}/referrers/{meera.id}/email").content.decode()
    assert escape("Found Meera's email. Used 1 credit; 46 left this month.") in page
    assert ApiCredential.objects.get(user=user, provider="hunter").credits_left == 46


# --- Without a key; who sees what ---


def test_without_a_hunter_key(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert f"/keys/hunter?next=%2Fjobs%2F{job.id}%23referrers" in page
    assert "Email HR at Northwind Labs" in page and "Add your free Hunter key (2 minutes)" in page
    assert f"/keys/hunter?next=%2Fjobs%2F{job.id}%23emails" in page
    with respx.mock(assert_all_called=False) as mock:
        hunter_calls = mock.route(host="api.hunter.io").respond(json={})
        one = signed_in.post(f"/jobs/{job.id}/referrers/{meera.id}/email").content.decode()
        hr = signed_in.post(f"/jobs/{job.id}/emails/hr").content.decode()
    assert not hunter_calls.called
    assert escape(services.NO_KEY) in one and escape(services.NO_KEY) in hr


def test_nobody_uses_another_users_emails(client: Client, user: User, other: User) -> None:
    client.force_login(user)
    job, meera, _ = people(client, user)
    with_hunter(user)
    find_hr(client, job)
    mine = EmailContact.objects.filter(user=user).first()
    assert mine is not None
    client.force_login(other)
    with_hunter(other)
    # Not their job at all.
    assert client.get(f"/jobs/{job.id}/emails").status_code == 404
    assert client.post(f"/jobs/{job.id}/emails/hr").status_code == 404
    # Even with the same job in their inbox, my people and addresses aren't theirs.
    UserJob.objects.create(user=other, job=job, origin=UserJob.Origin.PASTE)
    with respx.mock(assert_all_called=False) as mock:
        hunter_calls = mock.route(host="api.hunter.io").respond(json={})
        assert client.post(f"/jobs/{job.id}/referrers/{meera.id}/email").status_code == 404
        assert client.post(f"/jobs/{job.id}/emails/{mine.id}/verify").status_code == 404
    assert not hunter_calls.called
    page = client.get(f"/jobs/{job.id}/emails").content.decode()
    assert "northwind.example" not in page and "Find HR emails at Northwind Labs" in page


def test_email_actions_need_sign_in_and_post(client: Client, user: User) -> None:
    job = job_for(user)
    for url in (
        f"/jobs/{job.id}/emails",
        f"/jobs/{job.id}/emails/hr",
        f"/jobs/{job.id}/emails/drafts",
    ):
        response = client.post(url)
        assert response.status_code == 302 and response["Location"].startswith("/accounts/login")
    client.force_login(user)
    assert client.get(f"/jobs/{job.id}/emails").status_code == 200
    for url in (f"/jobs/{job.id}/emails/hr", f"/jobs/{job.id}/emails/drafts"):
        assert client.get(url).status_code == 405
