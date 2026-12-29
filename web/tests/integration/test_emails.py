# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Work emails without a key (spec 3.10, delta 2026-12-08): "Find their work emails" on the
referrers card and "Find HR emails" on the Email HR card, what each address says about
where it came from, the 7-day cache shared by everyone, the cold email to each address
with Open in Gmail, the Exa budget, limits, and who can see what. The public sources are
mocked (finder.discover; Exa with respx), and so is the AI service. Every person and
address here is made up. Needs Postgres (CI)."""

import html
import json
import re
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit, request_cache
from shortlist.emails import finder, services
from shortlist.emails.finder import Seen
from shortlist.emails.models import CompanyMail, EmailContact, MailForm
from shortlist.emails.views import DRAFTS_FAILED, SENT_CLOSED, SENT_TRACKED
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.tracker import followups
from shortlist.tracker import services as tracker
from shortlist.tracker.models import Application

from .test_jobs import AI
from .test_referrers import found, job_for
from .test_referrers_exa import stored

pytestmark = pytest.mark.django_db

DOMAIN = "northwind.example"
EXA = "https://api.exa.ai/search"
SEEN = [
    Seen(f"ananya.rao@{DOMAIN}", "Ananya Rao", "https://blog.example/launch"),
    Seen(f"vikram.shah@{DOMAIN}", "Vikram Shah", "https://blog.example/launch"),
    Seen(f"careers@{DOMAIN}", "", f"https://{DOMAIN}/careers"),
    Seen(f"hello@{DOMAIN}", "", f"https://{DOMAIN}/contact"),
    Seen(f"rohan.das@{DOMAIN}", "", f"https://{DOMAIN}/team"),
    Seen(f"support@{DOMAIN}", "", f"https://{DOMAIN}/contact"),
]
FOUND = finder.Found(DOMAIN, mx=True, seen=SEEN, counts={"site": 4, "web": 2})


class FakeLookup:
    """finder.discover: what the public sources say, and who asked."""

    def __init__(self, found: finder.Found) -> None:
        self.found = found
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, domain: str, company: str, *, exa_key: str) -> finder.Found:
        self.calls.append((domain, company, exa_key))
        return replace(self.found, domain=domain)


@pytest.fixture
def lookup(monkeypatch: pytest.MonkeyPatch) -> FakeLookup:
    fake = FakeLookup(FOUND)
    monkeypatch.setattr(finder, "discover", fake)
    return fake


@pytest.fixture(autouse=True)
def no_exa_key(settings: Any) -> None:
    settings.EXA_API_KEY = ""
    settings.EXA_MONTHLY_BUDGET_USD = 9.0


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


def people(client: Client, user: User) -> tuple[Job, ReferrerCandidate, ReferrerCandidate]:
    """A job with referrers already found, whose company domain is known
    (northwind.example)."""
    job = job_for(user)
    meera, rohan = found(user, job)
    job.refresh_from_db()
    return job, meera, rohan


def for_people(client: Client, job: Job, page: int = 1) -> str:
    response = client.post(f"/jobs/{job.id}/referrers/emails", {"page": str(page)})
    assert response.status_code == 200
    return response.content.decode()


def for_hr(client: Client, job: Job) -> str:
    response = client.post(f"/jobs/{job.id}/emails/hr")
    assert response.status_code == 200
    return response.content.decode()


def hr_job(user: User) -> Job:
    """A job without a known domain, whose post names an address at the company."""
    job = job_for(user)
    Job.objects.filter(pk=job.pk).update(
        description=f"{job.description}\n\nQuestions? Write to jobs@{DOMAIN}."
    )
    job.refresh_from_db()
    return job


def domain_job(user: User) -> Job:
    """A job whose company domain is known, with no address in its post."""
    job = job_for(user)
    Job.objects.filter(pk=job.pk).update(company_domain=DOMAIN)
    job.refresh_from_db()
    return job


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


# --- On the referrers card ---


def test_the_cards_offer_a_free_lookup_and_no_key(signed_in: Client, user: User) -> None:
    job, _, _ = people(signed_in, user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Find their work emails" in page and "Find HR emails at Northwind Labs" in page
    assert "Free · 10 left today" in page
    assert "Hunter" not in page and "/keys/hunter" not in page


def test_find_their_work_emails(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job, meera, rohan = people(signed_in, user)
    page = for_people(signed_in, job)
    assert lookup.calls == [(DOMAIN, "Northwind Labs", "")]
    contacts = {c.email: c for c in EmailContact.objects.filter(user=user, job=job)}
    # Rohan's own address is on the company's team page.
    public = contacts[f"rohan.das@{DOMAIN}"]
    assert public.candidate_id == rohan.id and public.source == EmailContact.Source.PUBLIC
    assert public.found_at == f"https://{DOMAIN}/team"
    assert public.basis == f"Published on {DOMAIN}/team"
    # Meera's isn't published: the company's pattern gives a likely one, and says so.
    likely = contacts[f"meera.iyer@{DOMAIN}"]
    assert likely.candidate_id == meera.id and likely.source == EmailContact.Source.LIKELY
    assert likely.basis == (
        f"{DOMAIN} addresses look like firstname.lastname@{DOMAIN} (3 of 3 public ones)"
    )
    assert likely.confidence == 100 and likely.found_at == ""
    # The hiring inbox, for the Email HR card; not the general or support ones.
    inbox = contacts[f"careers@{DOMAIN}"]
    assert inbox.source == EmailContact.Source.INBOX and inbox.candidate_id is None
    assert inbox.position == "Hiring inbox"
    assert f"hello@{DOMAIN}" not in contacts and f"support@{DOMAIN}" not in contacts
    # Eight "engineer number" people would all get the same likely address: only one does.
    assert sum(1 for e in contacts if e.startswith("engineer.number@")) == 1
    assert len(contacts) == 4
    # The card says what was found and how sure it is.
    assert (
        escape(
            f"Found 1 inbox the company publishes and 1 person's own public address at {DOMAIN}."
        )
        in page
    )
    assert "Likely means nobody checked it: it can bounce." in page
    assert f"meera.iyer@{DOMAIN}" in page and "Likely" in page and "Public" in page
    assert f'href="https://{DOMAIN}/team"' in page
    # Both cards change: the Email HR card is swapped in out of band, with the inbox.
    oob = page.split('<div id="emails" hx-swap-oob="innerHTML">', 1)
    assert len(oob) == 2 and f"careers@{DOMAIN}" in oob[1]
    # Nothing more to give: no button now.
    assert (
        "Find their work emails" not in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    )


def test_the_email_to_a_person_opens_in_gmail(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = people(signed_in, user)
    for_people(signed_in, job)
    with respx.mock:
        route = respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        page = signed_in.post(f"/jobs/{job.id}/referrers/notes").content.decode()
    sent = "".join(call.request.content.decode() for call in route.calls)
    kinds = {
        p["id"]: p["kinds"]
        for call in route.calls
        for p in json.loads(call.request.content)["people"]
    }
    assert kinds[str(meera.id)] == ["connection_note", "referral_request", "cold_email"]
    assert DOMAIN not in sent  # addresses never go to the AI service
    links = {link["to"][0]: link for link in gmail_links(page)}
    assert links[f"meera.iyer@{DOMAIN}"]["body"][0].startswith("Hi Meera,")
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    draft = OutreachDraft.objects.get(user=user, kind="cold_email", candidate_id=meera.id)
    assert draft.meta["email_contact_id"] == str(contact.id)


def test_only_the_20_on_the_card_get_an_address(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job = domain_job(user)
    people = stored(user, job, {"same": 15, "hr": 5, "lead": 5})  # 25 found, 20 shown
    page = for_people(signed_in, job)
    given = EmailContact.objects.filter(user=user, job=job, candidate__isnull=False)
    assert given.count() == 20
    assert "so 20 more people have a likely address" in page
    # Someone leaves: the next one moves up, and a press gives them theirs from the cache.
    shown = set(given.values_list("candidate_id", flat=True))  # leaves `given` unevaluated
    gone = next(p for p in people if p.id in shown)
    ReferrerCandidate.objects.filter(pk=gone.pk).update(status=ReferrerCandidate.Status.LEFT)
    assert "Find their work emails" in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    again = for_people(signed_in, job)
    assert "so 1 more person has a likely address" in again
    assert given.count() == 21 and len(lookup.calls) == 1


def test_a_domain_that_takes_no_email_gets_no_guesses(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    lookup.found = finder.Found(DOMAIN, mx=False)
    job, _, _ = people(signed_in, user)
    page = for_people(signed_in, job)
    assert escape(services.NO_MAIL.format(domain=DOMAIN)) in page
    assert not EmailContact.objects.filter(user=user).exists()
    assert escape(f"{DOMAIN} doesn't seem to take email") in page
    assert "Find their work emails" not in page


def test_too_few_addresses_to_tell(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    lookup.found = finder.Found(DOMAIN, mx=True, seen=[Seen(f"ananya.rao@{DOMAIN}", "Ananya Rao")])
    job, _, _ = people(signed_in, user)
    page = for_people(signed_in, job)
    assert escape(services.NOTHING.format(domain=DOMAIN)) in page
    assert f"we couldn't work one out from {DOMAIN}'s public addresses" in page  # template text
    assert "Find their work emails" not in page


# --- Searching the web for one person ---

TALK = "https://conf.example/talk"
ONE_ADDRESS = finder.Found(
    DOMAIN, mx=True, seen=[Seen(f"ananya.rao@{DOMAIN}", "Ananya Rao", "https://blog.example/a")]
)


class FakePerson:
    """finder.person: what pages about one person say, and who was searched for."""

    def __init__(self, seen: list[Seen], cost: float = 0.012) -> None:
        self.seen = seen
        self.cost = cost
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, key: str, name: str, domain: str) -> tuple[list[Seen], float]:
        self.calls.append((key, name, domain))
        return list(self.seen), self.cost


def search_for(client: Client, job: Job, person: ReferrerCandidate) -> str:
    response = client.post(f"/jobs/{job.id}/referrers/{person.id}/email-search", {"page": "1"})
    assert response.status_code == 200
    return response.content.decode()


def looked(
    client: Client, user: User, lookup: FakeLookup
) -> tuple[Job, ReferrerCandidate, ReferrerCandidate]:
    """People on the card, and a look at the company that found too little to help them."""
    lookup.found = ONE_ADDRESS
    job, meera, rohan = people(client, user)
    for_people(client, job)
    assert not EmailContact.objects.filter(user=user, candidate__isnull=False).exists()
    return job, meera, rohan


def test_search_the_web_for_one_persons_email(
    signed_in: Client,
    user: User,
    lookup: FakeLookup,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    job, meera, rohan = looked(signed_in, user, lookup)
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Search the web for" not in card  # no Exa key: no button
    settings.EXA_API_KEY = "exa-test"
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Search the web for Meera's email" in card and "20 left today" in card
    fake = FakePerson(
        [
            Seen(f"meera.iyer@{DOMAIN}", "Meera Iyer", TALK),
            Seen(f"vikram.shah@{DOMAIN}", "Vikram Shah", TALK),
        ]
    )
    monkeypatch.setattr(finder, "person", fake)
    page = search_for(signed_in, job, meera)
    assert fake.calls == [("exa-test", meera.full_name, DOMAIN)]
    # Meera's own address, published with her name.
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    assert contact.email == f"meera.iyer@{DOMAIN}"
    assert contact.source == EmailContact.Source.PUBLIC
    assert contact.found_at == TALK and contact.basis == "Published on conf.example/talk"
    # Three public addresses now agree, so the others get a likely one (one engineer:
    # the eight "engineer number" people would all get the same).
    likely = EmailContact.objects.get(user=user, job=job, candidate=rohan)
    assert likely.email == f"rohan.das@{DOMAIN}" and likely.source == EmailContact.Source.LIKELY
    assert (
        escape(
            "Found Meera's address, published on conf.example/talk. "
            "2 more people on the card got one too."
        )
        in page
    )
    # On the Exa ledger, with who it was for; what it found helps the next look.
    search = ReferrerSearch.objects.get(user=user, job=job, steps__kind=services.LOOKED_FOR)
    assert search.steps["candidate"] == str(meera.id) and search.cost_usd_micros == 12_000
    mail = CompanyMail.objects.get(domain=DOMAIN)
    assert f"meera.iyer@{DOMAIN}" in {s["email"] for s in mail.seen}
    assert mail.counts["person"] == 2
    # Asking again costs nothing.
    again = search_for(signed_in, job, meera)
    assert escape("Meera already has an address.") in again and len(fake.calls) == 1


def test_a_search_that_finds_nothing_says_so_once(
    signed_in: Client,
    user: User,
    lookup: FakeLookup,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.EXA_API_KEY = "exa-test"
    job, meera, _ = looked(signed_in, user, lookup)
    fake = FakePerson([Seen(f"press@{DOMAIN}", "", "https://news.example/x")])
    monkeypatch.setattr(finder, "person", fake)
    page = search_for(signed_in, job, meera)
    assert escape(services.PERSON_NONE.format(first="Meera", domain=DOMAIN)) in page
    assert not EmailContact.objects.filter(user=user, job=job, candidate=meera).exists()
    # Meera's row says so instead of offering it again; Rohan's still offers it.
    assert f"No page on the web gives Meera's address at {DOMAIN}." in page
    assert "Search the web for Meera's email" not in page
    assert "Search the web for Rohan's email" in page
    again = search_for(signed_in, job, meera)
    assert escape(services.SEARCHED.format(first="Meera", domain=DOMAIN)) in again
    assert len(fake.calls) == 1


def test_searches_for_one_person_have_limits(
    signed_in: Client,
    user: User,
    other: User,
    lookup: FakeLookup,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.EXA_API_KEY = "exa-test"
    monkeypatch.setattr(
        ratelimit, "EMAIL_PEOPLE", ratelimit.Limit("email_person", 1, timedelta(days=1))
    )
    job, meera, rohan = looked(signed_in, user, lookup)
    fake = FakePerson([])
    monkeypatch.setattr(finder, "person", fake)
    page = search_for(signed_in, job, meera)
    # Today's searches are used up: Rohan's button can't be pressed, the card offers the
    # user's own Exa key, and the server says no.
    assert "disabled>Search the web for Rohan's email" in page
    assert "add your free Exa key</a> to keep going" in page
    assert escape(services.PEOPLE_DAILY) in search_for(signed_in, job, rohan)
    assert len(fake.calls) == 1
    # The monthly Exa budget used up (with searches left today): still no search.
    monkeypatch.setattr(
        ratelimit, "EMAIL_PEOPLE", ratelimit.Limit("email_person", 5, timedelta(days=1))
    )
    settings.EXA_MONTHLY_BUDGET_USD = 0.0
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "disabled>Search the web for Rohan's email" in card
    assert escape(services.NO_BUDGET) in search_for(signed_in, job, rohan)
    # Nobody can search for someone on another user's card.
    signed_in.force_login(other)
    response = signed_in.post(f"/jobs/{job.id}/referrers/{rohan.id}/email-search", {"page": "1"})
    assert response.status_code == 404 and len(fake.calls) == 1


# --- The Email HR card ---


def test_find_hr_emails(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job = hr_job(user)
    page = for_hr(signed_in, job)
    # The domain came from the address in the job post, and is kept on the job.
    assert lookup.calls[0][:2] == (DOMAIN, "Northwind Labs")
    job.refresh_from_db()
    assert job.company_domain == DOMAIN
    # The address the post asks applicants to write to comes first.
    hr = services.hr(user, job)
    assert [c.email for c in hr] == [f"jobs@{DOMAIN}", f"careers@{DOMAIN}"]
    assert [c.basis for c in hr] == [services.IN_POST, f"Published on {DOMAIN}/careers"]
    assert f"careers@{DOMAIN}" in page and "Hiring inbox" in page
    assert escape(f"Published on {DOMAIN}/careers") in page and services.IN_POST in page
    assert "Writing an email to each one" in page
    assert '<div id="referrers" hx-swap-oob="innerHTML">' in page


def test_general_inboxes_when_there_is_no_hiring_one(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    lookup.found = finder.Found(
        DOMAIN, mx=True, seen=[s for s in SEEN if not s.email.startswith("careers@")]
    )
    job = domain_job(user)
    for_hr(signed_in, job)
    contacts = services.hr(user, job)
    assert [(c.email, c.position) for c in contacts] == [(f"hello@{DOMAIN}", "General inbox")]


def test_no_inbox_found(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    lookup.found = finder.Found(DOMAIN, mx=True)
    job = domain_job(user)
    page = for_hr(signed_in, job)
    assert f"We found no hiring inbox that Northwind Labs publishes at {DOMAIN}" in page
    assert "Find HR emails at" not in page.split('<div id="referrers"', 1)[0]


def test_each_inbox_gets_its_own_email(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job = domain_job(user)
    for_hr(signed_in, job)
    with respx.mock:
        route = respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        page = signed_in.post(f"/jobs/{job.id}/emails/drafts").content.decode()
    sent = json.loads(route.calls.last.request.content)["people"]
    assert [(p["first_name"], p["kinds"]) for p in sent] == [("", ["cold_email"])]
    assert "@" not in route.calls.last.request.content.decode()
    (link,) = gmail_links(page)
    assert link["to"] == [f"careers@{DOMAIN}"] and link["body"][0].startswith("Hi there,")
    assert "Writing an email to each one" not in page


def test_failed_hr_emails_offer_no_loop(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job = domain_job(user)
    for_hr(signed_in, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").respond(503)
        page = signed_in.post(f"/jobs/{job.id}/emails/drafts").content.decode()
    assert escape(DRAFTS_FAILED) in page and 'hx-trigger="load"' not in page


def test_new_templates_make_new_emails(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job = domain_job(user)
    for_hr(signed_in, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_messages)
        signed_in.post(f"/jobs/{job.id}/emails/drafts")
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(
        templates={"cold_email_body": "Hello {first_name}! {brief}"}
    )
    page = signed_in.get(f"/jobs/{job.id}/emails").content.decode()
    assert "Writing an email to each one" in page
    # One marked sent stays as it was sent: its follow-up quotes it.
    EmailContact.objects.filter(user=user, job=job).update(sent_at=timezone.now())
    page = signed_in.get(f"/jobs/{job.id}/emails").content.decode()
    assert "Writing an email to each one" not in page


# --- The company's domain, the cache and the Exa budget ---


def test_without_a_domain_nothing_is_looked_up(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job = job_for(user)
    page = for_hr(signed_in, job)
    assert escape(services.NO_DOMAIN.format(company="Northwind Labs")) in page
    assert lookup.calls == [] and not CompanyMail.objects.exists()


def test_a_company_named_by_its_website_needs_no_search_for_its_domain(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    """ "Parsewave.ai" is its own domain (delta 2026-12-09)."""
    job = job_for(user, company="Parsewave.ai")
    for_hr(signed_in, job)
    assert lookup.calls[0][:2] == ("parsewave.ai", "Parsewave.ai")
    job.refresh_from_db()
    assert job.company_domain == "parsewave.ai"


def test_an_earlier_look_up_is_found_by_another_name_of_the_company(
    signed_in: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    """Someone looked up "CodeRabbit"; a job at "CodeRabbit AI" uses what they found,
    but only a domain named like it."""
    CompanyMail.objects.create(
        domain="coderabbit.ai", company_key="coderabbit", mx=True, checked_at=timezone.now()
    )
    job = job_for(user, company="CodeRabbit AI")
    for_hr(signed_in, job)
    job.refresh_from_db()
    assert job.company_domain == "coderabbit.ai"
    assert lookup.calls == []  # fresh from the cache
    CompanyMail.objects.create(
        domain="scaleventures.example", company_key="scale", mx=True, checked_at=timezone.now()
    )
    # Another user's job: the same post pasted again by this user would be this job.
    signed_in.force_login(other)
    theirs = job_for(other, company="Scale AI")
    page = for_hr(signed_in, theirs)
    assert escape(services.NO_DOMAIN.format(company="Scale AI")) in page


def test_a_second_look_within_7_days_costs_nothing(
    client: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    client.force_login(user)
    job = domain_job(user)
    for_hr(client, job)
    mail = CompanyMail.objects.get(domain=DOMAIN)
    assert mail.mx is True
    assert {s["email"] for s in mail.seen} == {s.email for s in SEEN}
    # My job named the domain, so it isn't handed to anyone's job by company name.
    assert mail.company_key == ""
    # Someone else with a job at the same domain: their own inbox, no new lookup.
    client.force_login(other)
    theirs = domain_job(other)
    page = client.get(f"/jobs/{theirs.id}/emails").content.decode()
    assert "Find HR emails at Northwind Labs" in page  # nothing of mine shows
    for_hr(client, theirs)
    assert len(lookup.calls) == 1  # the same domain, from the cache
    assert [c.email for c in services.hr(other, theirs)] == [f"careers@{DOMAIN}"]
    # After 7 days, a press looks again.
    CompanyMail.objects.update(checked_at=timezone.now() - timedelta(days=8))
    EmailContact.objects.filter(user=other).delete()
    for_hr(client, theirs)
    assert len(lookup.calls) == 2


def test_exa_finds_the_domain_and_its_cost_counts(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.EXA_API_KEY = "exa-test-key-not-real"
    lookup.found = replace(FOUND, cost_usd=0.017)
    job = job_for(user)
    company = {"results": [{"url": f"https://www.{DOMAIN}/", "title": "Northwind Labs"}],
               "costDollars": {"total": 0.007}}  # fmt: skip
    with respx.mock:
        route = respx.post(EXA).respond(json=company)
        for_hr(signed_in, job)
    assert json.loads(route.calls.last.request.content)["category"] == "company"
    assert lookup.calls[0] == (DOMAIN, "Northwind Labs", "exa-test-key-not-real")
    spent = ReferrerSearch.objects.get(user=user, job=job)
    assert spent.provider == "exa" and spent.steps["kind"] == "emails"
    assert spent.cost_usd_micros == 24_000


def test_a_users_post_never_decides_another_users_domain(
    client: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    """Security audit, 2026-12-09: a post naming "hr@acmecareers.com" for Acme pointed
    every other Acme job whose post named no domain at the poster's domain."""
    client.force_login(user)
    for_hr(client, domain_job(user))  # my post says the domain
    client.force_login(other)
    theirs = job_for(other)  # theirs doesn't
    page = for_hr(client, theirs)
    assert escape(services.NO_DOMAIN.format(company="Northwind Labs")) in page
    theirs.refresh_from_db()
    assert theirs.company_domain == "" and len(lookup.calls) == 1


def test_a_domain_exas_company_search_named_is_reused_by_company_name(
    client: Client, user: User, other: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.EXA_API_KEY = "exa-test-key-not-real"
    client.force_login(user)
    company = {"results": [{"url": f"https://www.{DOMAIN}/", "title": "Northwind Labs"}],
               "costDollars": {"total": 0.007}}  # fmt: skip
    with respx.mock:
        respx.post(EXA).respond(json=company)
        for_hr(client, job_for(user))
    assert CompanyMail.objects.get(domain=DOMAIN).company_key == "northwind"
    client.force_login(other)
    theirs = job_for(other)
    with respx.mock(assert_all_called=False) as mock:
        exa_calls = mock.post(EXA).respond(json={})
        for_hr(client, theirs)
    assert not exa_calls.called and len(lookup.calls) == 1  # by name, from the cache
    assert [c.email for c in services.hr(other, theirs)] == [f"careers@{DOMAIN}"]


def test_over_the_exa_budget_exa_isnt_used(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.EXA_API_KEY = "exa-test-key-not-real"
    settings.EXA_MONTHLY_BUDGET_USD = 0.0
    job = hr_job(user)
    with respx.mock(assert_all_called=False) as mock:
        exa_calls = mock.post(EXA).respond(json={})
        for_hr(signed_in, job)
    assert not exa_calls.called and lookup.calls[0][2] == ""


# --- Limits and who can see what ---


def test_ten_lookups_a_day(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    job = domain_job(user)
    for _ in range(ratelimit.EMAIL_SEARCHES.max_hits):
        assert ratelimit.hit(user, ratelimit.EMAIL_SEARCHES)
    page = for_hr(signed_in, job)
    assert escape(services.DAILY) in page and lookup.calls == []
    assert "Today's free lookups are used" in page and "disabled" in page
    assert "add your free Exa key</a> to keep going" in page


def test_nobody_uses_another_users_emails(
    client: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    client.force_login(user)
    job, _, _ = people(client, user)
    for_people(client, job)
    mine = EmailContact.objects.filter(user=user).first()
    assert mine is not None
    client.force_login(other)
    # Not their job at all.
    assert client.get(f"/jobs/{job.id}/emails").status_code == 404
    assert client.post(f"/jobs/{job.id}/emails/hr").status_code == 404
    assert client.post(f"/jobs/{job.id}/referrers/emails").status_code == 404
    assert client.post(f"/jobs/{job.id}/emails/{mine.id}/sent", {"sent": "1"}).status_code == 404
    # Even with the same job in their inbox, my people and addresses aren't theirs.
    UserJob.objects.create(user=other, job=job, origin=UserJob.Origin.PASTE)
    assert client.post(f"/jobs/{job.id}/emails/{mine.id}/sent", {"sent": "1"}).status_code == 404
    page = client.get(f"/jobs/{job.id}/emails").content.decode()
    assert f"careers@{DOMAIN}" not in page and "Find HR emails at Northwind Labs" in page
    assert not EmailContact.objects.filter(user=other).exists()


def test_addresses_from_the_github_days_are_redone(user: User) -> None:
    from importlib import import_module

    from django.apps import apps

    migration = import_module("shortlist.emails.migrations.0005_redo_github_era_emails")
    job = domain_job(user)

    def contact(email: str, source: str, **fields: Any) -> EmailContact:
        return EmailContact.objects.create(user=user, job=job, email=email, source=source, **fields)

    likely = contact(f"meera@{DOMAIN}", "likely")
    public = contact(f"rohan.das@{DOMAIN}", "public")
    sent = contact(f"asha@{DOMAIN}", "likely", sent_at=timezone.now())
    inbox = contact(f"careers@{DOMAIN}", "inbox")
    later = contact(f"karan@{DOMAIN}", "likely")
    before = migration.GITHUB_DROPPED - timedelta(minutes=20)
    EmailContact.objects.exclude(pk=later.pk).update(created_at=before)
    EmailContact.objects.filter(pk=later.pk).update(
        created_at=migration.GITHUB_DROPPED + timedelta(minutes=1)
    )
    for c in (likely, sent):
        OutreachDraft.objects.create(
            user=user, job=job, kind="cold_email", subject="s", body="Hi",
            meta={"email_contact_id": str(c.id)},
        )  # fmt: skip
    migration.forget(apps, None)
    left = set(EmailContact.objects.values_list("pk", flat=True))
    assert left == {sent.pk, inbox.pk, later.pk} and public.pk not in left
    drafts = OutreachDraft.objects.filter(kind="cold_email")
    assert [d.meta["email_contact_id"] for d in drafts] == [str(sent.id)]


def test_hunters_addresses_become_the_closest_kind_shortlist_has(user: User) -> None:
    """Migration 0009 run for real: back to 0008, where Hunter's sources and its
    "doesn't exist" check still exist, then forward again."""
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    before = [("emails", "0008_test_sends")]
    job = domain_job(user)
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    old = executor.loader.project_state([*before, ("outreach", "0001_initial")]).apps
    contacts = old.get_model("emails", "EmailContact").objects
    drafts = old.get_model("outreach", "OutreachDraft").objects

    def contact(name: str, source: str, verification: str = "unknown", **fields: Any) -> Any:
        return contacts.create(
            user_id=user.pk, job_id=job.pk, email=f"{name}@{DOMAIN}", source=source,
            verification=verification, **fields,
        )  # fmt: skip

    contact("meera", "hunter_finder", "valid")
    contact("careers", "hunter_domain", "risky")
    dead = contact("nobody", "hunter_finder", "invalid")
    sent = contact("rohan.das", "hunter_finder", "invalid", sent_at=timezone.now())
    contact("asha", "public")
    for c in (dead, sent):
        drafts.create(
            user_id=user.pk, job_id=job.pk, kind="cold_email", subject="s", body="Hi",
            meta={"email_contact_id": str(c.id)},
        )  # fmt: skip
    with connection.cursor() as cursor:
        # Postgres won't alter a table with foreign key checks still waiting on new rows.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor.loader.build_graph()
    executor.migrate([("emails", "0009_remove_hunter")])

    assert dict(EmailContact.objects.values_list("email", "source")) == {
        f"meera@{DOMAIN}": "likely",
        f"careers@{DOMAIN}": "inbox",
        f"rohan.das@{DOMAIN}": "likely",  # Hunter said it doesn't exist, but it was sent
        f"asha@{DOMAIN}": "public",
    }
    left = OutreachDraft.objects.filter(kind="cold_email")
    assert [d.meta["email_contact_id"] for d in left] == [str(sent.id)]


def test_hunters_and_pdls_pages_are_gone(signed_in: Client, user: User) -> None:
    job, meera, _ = people(signed_in, user)
    assert signed_in.post(f"/jobs/{job.id}/referrers/{meera.id}/email").status_code == 404
    assert signed_in.post(f"/jobs/{job.id}/referrers/{meera.id}/replace").status_code == 404
    assert signed_in.get("/keys/hunter").status_code == 404
    assert signed_in.get("/keys/pdl").status_code == 404


def test_email_actions_need_sign_in_and_post(client: Client, user: User) -> None:
    job = job_for(user)
    someone = uuid.uuid4()
    for url in (
        f"/jobs/{job.id}/emails",
        f"/jobs/{job.id}/emails/hr",
        f"/jobs/{job.id}/emails/drafts",
        f"/jobs/{job.id}/referrers/emails",
        f"/jobs/{job.id}/referrers/{someone}/email-search",
        f"/jobs/{job.id}/referrers/{someone}/email-guess",
        f"/jobs/{job.id}/emails/{someone}/outcome",
    ):
        response = client.post(url)
        assert response.status_code == 302 and response["Location"].startswith("/accounts/login")
    client.force_login(user)
    assert client.get(f"/jobs/{job.id}/emails").status_code == 200
    for url in (
        f"/jobs/{job.id}/emails/hr",
        f"/jobs/{job.id}/emails/drafts",
        f"/jobs/{job.id}/referrers/emails",
        f"/jobs/{job.id}/referrers/{someone}/email-search",
        f"/jobs/{job.id}/referrers/{someone}/email-guess",
        f"/jobs/{job.id}/emails/{someone}/outcome",
    ):
        assert client.get(url).status_code == 405


# --- The user's own Exa key, once the free lookups are used (delta 2026-12-08) ---

OWN_KEY = "exa-own-key-not-real-9876"


def test_after_todays_free_lookups_your_own_exa_key_keeps_going(
    signed_in: Client, user: User, lookup: FakeLookup, settings: Any
) -> None:
    settings.EXA_API_KEY = "exa-test"
    lookup.found = replace(FOUND, cost_usd=0.034)
    job = domain_job(user)
    for _ in range(ratelimit.EMAIL_SEARCHES.max_hits):
        ratelimit.hit(user, ratelimit.EMAIL_SEARCHES)
    page = for_hr(signed_in, job)
    assert escape(services.DAILY) in page and not lookup.calls
    assert "add your free Exa key</a> to keep going" in page
    keys.save(user, "exa", OWN_KEY, now=timezone.now())
    page = for_hr(signed_in, job)
    assert lookup.calls == [(DOMAIN, "Northwind Labs", OWN_KEY)]
    assert "This search used your own Exa key." in page
    search = ReferrerSearch.objects.get(user=user, job=job, steps__kind=services.LOOKED)
    assert search.provider == "exa_own" and search.cost_usd_micros == 34_000


def test_a_person_search_on_your_own_exa_key(
    signed_in: Client,
    user: User,
    lookup: FakeLookup,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    settings.EXA_API_KEY = "exa-test"
    monkeypatch.setattr(
        ratelimit, "EMAIL_PEOPLE", ratelimit.Limit("email_person", 0, timedelta(days=1))
    )
    job, meera, _ = looked(signed_in, user, lookup)
    keys.save(user, "exa", OWN_KEY, now=timezone.now())
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "so it uses your Exa key" in card
    assert "disabled>Search the web for Meera" not in card
    fake = FakePerson([])
    monkeypatch.setattr(finder, "person", fake)
    search_for(signed_in, job, meera)
    assert fake.calls == [(OWN_KEY, meera.full_name, DOMAIN)]
    search = ReferrerSearch.objects.get(user=user, job=job, steps__kind=services.LOOKED_FOR)
    assert search.provider == "exa_own"


# --- Guessing, and what happened after sending (delta 2026-12-08) ---


def guess_for(client: Client, job: Job, person: ReferrerCandidate) -> str:
    response = client.post(f"/jobs/{job.id}/referrers/{person.id}/email-guess", {"page": "1"})
    assert response.status_code == 200
    return response.content.decode()


def tell(client: Client, job: Job, contact: EmailContact, outcome: str) -> str:
    response = client.post(
        f"/jobs/{job.id}/emails/{contact.id}/outcome",
        {"outcome": outcome, "card": "referrers", "page": "1"},
    )
    assert response.status_code == 200
    return response.content.decode()


def test_a_guess_that_goes_through_gives_everyone_an_address(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, rohan = looked(signed_in, user, lookup)
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Guess Meera's address" in card and "Guess Rohan's address" in card
    page = guess_for(signed_in, job, meera)
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    assert contact.email == f"meera@{DOMAIN}" and contact.source == EmailContact.Source.GUESS
    assert contact.form == "first"
    assert contact.basis == (
        f"Guess 1: firstname@{DOMAIN}. Nothing public shows how {DOMAIN}'s addresses look."
    )
    assert escape(services.GUESSED.format(email=f"meera@{DOMAIN}", first="Meera")) in page
    assert "It bounced" in page and "No bounce after 30 minutes" in page
    # Nobody else gets one yet: a guess is tested with one email first.
    assert EmailContact.objects.filter(user=user, job=job, candidate__isnull=False).count() == 1
    page = tell(signed_in, job, contact, "went")
    contact.refresh_from_db()
    assert contact.outcome == EmailContact.Outcome.WENT and contact.outcome_at is not None
    row = MailForm.objects.get(domain=DOMAIN, form="first")
    assert (row.went, row.bounced, row.public) == (1, 0, False)
    # It went through, so the form is the company's: everyone else on the card gets it
    # (one of the eight "engineer number" people: they'd all get the same address).
    likely = EmailContact.objects.get(user=user, job=job, candidate=rohan)
    assert likely.email == f"rohan@{DOMAIN}" and likely.source == EmailContact.Source.LIKELY
    assert likely.basis == (
        f"Emails to firstname@{DOMAIN} went through for Shortlist users (1 of 1 sent)"
    )
    assert likely.form == "first" and likely.confidence == 100
    assert (
        escape(
            f"Marked as went through, so {DOMAIN}'s addresses look like firstname@{DOMAIN}: "
            "2 more people on the card got an address in that form."
        )
        in page
    )
    assert "Went through" in page


def test_what_went_through_helps_the_next_person_asking(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    MailForm.objects.create(domain=DOMAIN, form="first.last", went=1, updated_at=timezone.now())
    lookup.found = ONE_ADDRESS
    job, meera, _ = people(signed_in, user)
    page = for_people(signed_in, job)
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    assert contact.email == f"meera.iyer@{DOMAIN}" and contact.source == EmailContact.Source.LIKELY
    assert (
        f"Emails that Shortlist users sent to firstname.lastname@{DOMAIN} went through (1 of 1)"
        in page
    )


def test_one_user_counts_once_for_a_form_however_many_guesses_they_mark(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    """Security audit, 2026-12-09: two bounces marked by one user ruled a company's
    form out for everyone."""
    job, meera, rohan = looked(signed_in, user, lookup)
    guess_for(signed_in, job, meera)
    guess_for(signed_in, job, rohan)
    first = EmailContact.objects.get(user=user, job=job, candidate=meera)
    second = EmailContact.objects.get(user=user, job=job, candidate=rohan)
    assert first.form == second.form
    tell(signed_in, job, first, "bounced")
    tell(signed_in, job, second, "bounced")
    row = MailForm.objects.get(domain=DOMAIN, form=first.form)
    assert row.bounced == 1 and not services.ruled_out(row)
    tell(signed_in, job, first, "")  # the other bounce still stands
    assert MailForm.objects.get(domain=DOMAIN, form=first.form).bounced == 1
    tell(signed_in, job, second, "")
    assert MailForm.objects.get(domain=DOMAIN, form=first.form).bounced == 0


def test_a_bounced_guess_offers_the_next_form(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = looked(signed_in, user, lookup)
    guess_for(signed_in, job, meera)
    first = EmailContact.objects.get(user=user, job=job, candidate=meera)
    page = tell(signed_in, job, first, "bounced")
    assert escape(services.BOUNCED.format(first="Meera")) in page
    assert "Try another guess" in page and "This address bounced." in page
    assert MailForm.objects.get(domain=DOMAIN, form="first").bounced == 1
    # A bounce gives nobody anything.
    assert EmailContact.objects.filter(user=user, candidate__isnull=False).count() == 1
    page = guess_for(signed_in, job, meera)
    second = EmailContact.objects.filter(user=user, job=job, candidate=meera).exclude(pk=first.pk)
    assert [c.email for c in second] == [f"meera.iyer@{DOMAIN}"]
    assert second[0].form == "first.last" and second[0].basis.startswith(
        "Guess 2: firstname.lastname@"
    )
    assert f"meera.iyer@{DOMAIN}" in page
    # Undo puts the count back.
    tell(signed_in, job, first, "")
    first.refresh_from_db()
    assert first.outcome == "" and first.outcome_at is None
    assert MailForm.objects.get(domain=DOMAIN, form="first").bounced == 0


def test_two_bounces_rule_out_the_public_pattern(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    MailForm.objects.create(domain=DOMAIN, form="first.last", bounced=2, updated_at=timezone.now())
    job, meera, rohan = people(signed_in, user)
    page = for_people(signed_in, job)
    assert not EmailContact.objects.filter(user=user, job=job, candidate=meera).exists()
    published = EmailContact.objects.get(user=user, job=job, candidate=rohan)
    assert published.source == EmailContact.Source.PUBLIC  # on the team page, so it stays
    assert escape(services.TRY_ONE) in page


def test_a_public_pattern_is_remembered_for_guessing_elsewhere(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, _, _ = people(signed_in, user)
    for_people(signed_in, job)
    row = MailForm.objects.get(domain=DOMAIN)
    assert row.form == "first.last" and row.public and (row.went, row.bounced) == (0, 0)
    assert services.learned_order()[0] == "first.last"


def test_guesses_start_with_forms_that_work_elsewhere(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    now = timezone.now()
    for domain in ("a.example", "b.example"):
        MailForm.objects.create(domain=domain, form="flast", public=True, updated_at=now)
    job, meera, _ = looked(signed_in, user, lookup)
    guess_for(signed_in, job, meera)
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    assert contact.email == f"miyer@{DOMAIN}"


def test_no_follow_up_to_a_bounced_address(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = looked(signed_in, user, lookup)
    guess_for(signed_in, job, meera)
    contact = EmailContact.objects.get(user=user, job=job, candidate=meera)
    EmailContact.objects.filter(pk=contact.pk).update(sent_at=timezone.now())
    application = Application.objects.create(
        user=user, job=job, applied_at=timezone.now(), channels=[Application.Channel.EMAIL]
    )
    assert [t.contact.pk for t in followups.targets(application) if t.contact] == [contact.pk]
    tell(signed_in, job, contact, "bounced")
    assert not [t for t in followups.targets(application) if t.contact]


def test_nobody_marks_or_guesses_for_another_user(
    client: Client, user: User, other: User, lookup: FakeLookup
) -> None:
    client.force_login(user)
    job, meera, _ = looked(client, user, lookup)
    guess_for(client, job, meera)
    mine = EmailContact.objects.get(user=user, candidate=meera)
    assert (
        client.post(f"/jobs/{job.id}/emails/{mine.id}/outcome", {"outcome": "maybe"}).status_code
        == 400
    )
    client.force_login(other)
    url = f"/jobs/{job.id}/emails/{mine.id}/outcome"
    assert client.post(url, {"outcome": "went"}).status_code == 404
    UserJob.objects.create(user=other, job=job, origin=UserJob.Origin.PASTE)
    assert client.post(url, {"outcome": "went"}).status_code == 404
    page = guess_for(client, job, meera)
    assert escape(services.NOT_ON_CARD) in page
    assert not MailForm.objects.exists()
    assert not EmailContact.objects.filter(user=other).exists()


def test_the_card_says_who_runs_the_mail(signed_in: Client, user: User, lookup: FakeLookup) -> None:
    lookup.found = replace(ONE_ADDRESS, provider=finder.GOOGLE)
    job, meera, _ = people(signed_in, user)
    page = for_people(signed_in, job)
    assert CompanyMail.objects.get(domain=DOMAIN).provider == finder.GOOGLE
    assert f"{DOMAIN}'s mail runs on Google Workspace" in page
    page = guess_for(signed_in, job, meera)
    assert "runs on Google Workspace, which sends back a bounce" in page


def test_in_a_request_the_domain_and_budget_are_read_once_and_never_stale(
    rf: RequestFactory, user: User
) -> None:
    """The people and HR cards share one read of the company's mail row and of the Exa
    budget (common/request_cache); what a look-up writes shows at once."""
    job = domain_job(user)
    mail = CompanyMail.objects.create(domain=DOMAIN, mx=True, checked_at=timezone.now())
    seen: dict[str, Any] = {}

    def view(request: HttpRequest) -> HttpResponse:
        now = timezone.now()
        with CaptureQueriesContext(connection) as reads:
            assert services.mail_for(job) == services.mail_for(job) == mail
            assert referrers.exa_spent(now) == referrers.exa_spent(now) == (0, 0)
        seen["reads"] = len(reads.captured_queries)
        services._merge(mail, [Seen(email=f"asha.rao@{DOMAIN}", where=f"https://{DOMAIN}/team")])
        merged = services.mail_for(job)
        assert merged is not None and merged.counts.get("person") == 1
        ReferrerSearch.objects.create(
            user=user, job=job, company_domain=DOMAIN, provider=referrers.EXA, cost_usd_micros=5_000
        )
        referrers.forget_exa_spent()
        assert referrers.exa_spent(now) == (5_000, 5_000)
        return HttpResponse("ok")

    assert request_cache.RequestCacheMiddleware(view)(rf.get("/")).status_code == 200
    assert seen["reads"] == 2


def test_a_second_click_while_looking_waits(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, _, _ = people(signed_in, user)
    with locks.held("emails", user.pk, job.pk):  # the first click's look
        page = for_people(signed_in, job)
    assert escape(services.ALREADY_RUNNING) in page and lookup.calls == []


def test_no_transaction_is_open_while_the_sources_answer(
    signed_in: Client, user: User, lookup: FakeLookup, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, _, _ = people(signed_in, user)
    baseline, depths = len(connection.savepoint_ids), []

    def discover(*args: Any, **kwargs: Any) -> finder.Found:
        depths.append(len(connection.savepoint_ids))
        return lookup(*args, **kwargs)

    monkeypatch.setattr(finder, "discover", discover)
    for_people(signed_in, job)
    assert depths == [baseline]
    assert EmailContact.objects.filter(user=user, job=job).exists()  # still saved


# --- What the card says is true (2026-12-25) ---


def test_the_address_in_the_post_is_offered_whoever_it_belongs_to(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    """ "Send your CV to priya.nair@…" was read, and then never shown."""
    job = domain_job(user)
    Job.objects.filter(pk=job.pk).update(
        description=f"Send your CV to Priya Nair, priya.nair@{DOMAIN}. "
        f"For reasonable accommodations: accommodations@{DOMAIN}."
    )
    page = for_hr(signed_in, job)
    asked, hiring = services.hr(user, job)
    assert (asked.email, asked.full_name) == (f"priya.nair@{DOMAIN}", "Priya Nair")
    assert asked.position == "Named in the job post" and asked.basis == services.IN_POST
    assert (hiring.email, hiring.position) == (f"careers@{DOMAIN}", "Hiring inbox")
    assert "Named in the job post" in page and "accommodations@" not in page


def test_a_look_exa_failed_in_keeps_what_was_known_and_is_done_again_soon(
    user: User, lookup: FakeLookup, settings: Any
) -> None:
    """One busy minute at Exa left everyone with an empty list for a week."""
    settings.EXA_API_KEY = "exa-test"
    job = domain_job(user)
    now = timezone.now()
    known = {"email": f"ananya.rao@{DOMAIN}", "name": "Ananya Rao", "where": "https://b.example"}
    old = CompanyMail.objects.create(
        domain=DOMAIN, mx=True, seen=[known], checked_at=now - timedelta(days=8)
    )
    lookup.found = finder.Found(DOMAIN, mx=True, exa_error="busy")
    services.find(user, job)
    old.refresh_from_db()
    assert old.seen == [known]
    assert services.fresh(old, now) and not services.fresh(old, now + timedelta(hours=2))


def test_a_look_without_exa_lasts_a_day_not_a_week(user: User, lookup: FakeLookup) -> None:
    services.find(user, domain_job(user))
    mail, now = CompanyMail.objects.get(domain=DOMAIN), timezone.now()
    assert services.fresh(mail, now + timedelta(hours=20))
    assert not services.fresh(mail, now + timedelta(hours=25))


def test_a_guess_says_what_is_known_about_the_companys_addresses(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = people(signed_in, user)
    for_people(signed_in, job)
    likely = EmailContact.objects.get(user=user, job=job, candidate=meera)
    assert likely.email == f"meera.iyer@{DOMAIN}"
    tell(signed_in, job, likely, "bounced")
    guess_for(signed_in, job, meera)
    guess = EmailContact.objects.get(user=user, job=job, candidate=meera, source="guess")
    assert "Nothing public shows" not in guess.basis
    assert guess.basis.endswith("Meera's address didn't work in the form most there have.")


def test_a_name_too_short_for_an_address_is_said_so(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = looked(signed_in, user, lookup)
    ReferrerCandidate.objects.filter(pk=meera.pk).update(full_name="S K")
    page = guess_for(signed_in, job, meera)
    assert escape(services.NO_NAME.format(name="S K")) in page
    assert not EmailContact.objects.filter(candidate=meera).exists()


def test_try_another_guess_stays_when_a_new_look_is_due(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job, meera, _ = looked(signed_in, user, lookup)
    guess_for(signed_in, job, meera)
    tell(signed_in, job, EmailContact.objects.get(candidate=meera), "bounced")
    CompanyMail.objects.update(checked_at=timezone.now() - timedelta(days=8))
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Find their work emails" in card and "Try another guess" in card


def test_undoing_i_sent_it_takes_it_out_of_the_tracker(
    signed_in: Client, user: User, lookup: FakeLookup
) -> None:
    job = domain_job(user)
    for_hr(signed_in, job)
    (contact,) = services.hr(user, job)
    application, _ = tracker.apply(user, job, channels=["cold_apply"])
    url = f"/jobs/{job.id}/emails/{contact.id}/sent"

    def press(sent: str) -> tuple[str, int, list[str]]:
        page = signed_in.post(url, {"sent": sent}).content.decode()
        application.refresh_from_db()
        return page, application.events.filter(type="email_sent").count(), application.channels

    page, events, channels = press("1")
    assert escape(SENT_TRACKED) in page and events == 1 and "email" in channels
    assert press("1")[1] == 1  # a double click is one email
    assert press("0")[1:] == (0, ["cold_apply"])
    # After the last follow-up only the close is left: no other one is promised.
    Application.objects.filter(pk=application.pk).update(next_action="close")
    page, _, _ = press("1")
    assert "a follow-up comes" not in page and escape(SENT_CLOSED) in page
    press("0")
    # Nothing is promised about an application that's over.
    tracker.set_status(application, "rejected")
    page, events, _ = press("1")
    assert "a follow-up comes" not in page and escape(SENT_CLOSED) in page and events == 1
