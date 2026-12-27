# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Finding referrers (delta 2026-12-08): Shortlist's own Exa key searches
public profiles, a few searches a day per user inside a monthly budget, and keeps
everyone who works at the company now. Exa is mocked with respx; every person here is
made up. Needs Postgres (CI)."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from django.db import connection
from django.test import Client
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.profiles.models import Profile, ProfileEntry
from shortlist.profiles.services import get_profile
from shortlist.referrers import exa, links, services
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch

from .test_jobs import AI
from .test_referrers import _notes_reply, job_for

pytestmark = pytest.mark.django_db

KEY = "exa-test-key-not-real"


def person(
    n: int,
    name: str,
    title: str,
    *,
    company: str = "Northwind Labs",
    start: str = "2021-03",
    end: str | None = None,
    school: str = "",
    city: str = "Bengaluru, Karnataka, India",
    past: tuple[str, ...] = (),
    url: str = "",
) -> dict[str, Any]:
    work: list[dict[str, Any]] = [
        {"title": title, "company": {"name": company}, "dates": {"from": start, "to": end}}
    ]
    work += [
        {"title": "Intern", "company": {"name": p}, "dates": {"from": "2019-01", "to": "2019-06"}}
        for p in past
    ]
    return {
        "url": url or f"https://www.linkedin.com/in/fixture-person-{n}",
        "title": f"{name} - {title} - {company} | LinkedIn",
        "entities": [
            {
                "id": f"person-{n}",
                "type": "person",
                "properties": {
                    "name": name,
                    "location": city,
                    "workHistory": work,
                    "educationHistory": [{"institution": {"name": school}}] if school else [],
                },
            }
        ],
    }


ALUMNI = [
    person(1, "Meera Alum", "Data Analyst", school="Example Institute of Technology, Ranchi"),
    person(2, "Kabir Alum", "Software Engineer", school="EIT Ranchi", start="2018-07"),
]
SAME_ROLE = [
    person(
        3, "Rohan Senior", "Senior Backend Engineer", start="2019-02", past=("Contoso Analytics",)
    ),
    person(4, "Tara Newer", "Software Engineer", start="2025-01"),
    person(5, "Left Already", "Software Engineer", end="2024-05"),
    person(6, "Else Where", "Software Engineer", company="Contoso Analytics"),
]
MANAGERS = [person(7, "Mia Manager", "Engineering Manager", start="2020-01")]
RECRUITERS = [
    person(8, "Rita Recruiter", "Technical Recruiter", url="https://people.example.com/rita"),
    person(9, "Far Away", "Recruiter", city="Pune, Maharashtra, India"),
]
LEADERS = [person(10, "Lena Founder", "Co-founder & CTO", start="2017-05")]
# Anyone who works there: someone new, and Rohan again (he's kept once).
OTHERS = [person(11, "Priya Designer", "Product Designer", start="2022-04"), SAME_ROLE[0]]
# Only further down the results, which "Find more people" asks for.
DEEPER = [person(12, "Neel Newhire", "Backend Engineer", start="2026-06")]


class FakeExa:
    """Answers each search by what it asks for, like Exa would, and records them."""

    def __init__(self, *, fail: int | None = None, key: str = KEY) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.fail = fail
        self.key = key

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        assert request.headers["x-api-key"] == self.key
        if self.fail:
            return httpx.Response(self.fail, json={"error": "nope"})
        query = body["query"]
        results = (
            ALUMNI
            if "studied at" in query
            else [*MANAGERS, *LEADERS]
            if "founders" in query
            else RECRUITERS
            if "recruiters" in query
            else OTHERS
            if query.startswith("people who work at")
            else SAME_ROLE
        )
        if body["numResults"] > 10:
            results = [*results, *DEEPER]
        return httpx.Response(200, json={"results": results, "costDollars": {"total": 0.007}})


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.exa@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture(autouse=True)
def exa_key(settings: Any) -> None:
    settings.EXA_API_KEY = KEY
    settings.EXA_MONTHLY_BUDGET_USD = 9.0


def with_college(user: User) -> None:
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(college_name="EIT Ranchi")


def find(client: Client, job: Job, fake: FakeExa) -> str:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(exa.URL).mock(side_effect=fake)
        response = client.post(f"/jobs/{job.id}/referrers/find")
    assert response.status_code == 200
    return response.content.decode()


def test_the_card_offers_free_people_search(signed_in: Client, user: User) -> None:
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Free: 5 of 5 searches left today." in page
    assert "Find people at Northwind Labs" in page
    assert "The best 20 people Shortlist can find at Northwind Labs, 10 a page" in page
    assert "Sample people" not in page


def test_your_own_network_comes_before_the_people_search(signed_in: Client, user: User) -> None:
    """Connections first (delta 2026-12-09): LinkedIn's own filters, above the search."""
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert page.index("Start with people you know") < page.index("Find people at Northwind Labs")
    for network in ("F", "S"):
        url = escape(links.people_search("Northwind Labs", network=network))
        link = f'href="{url}" class="btn btn-secondary" target="_blank" rel="noopener noreferrer"'
        assert link in page
    assert "Your connections at Northwind Labs" in page
    assert "Friends of your connections at Northwind Labs" in page


def test_exa_finds_everyone_who_works_there_now_ranked_with_reasons(
    signed_in: Client, user: User
) -> None:
    with_college(user)
    ProfileEntry.objects.create(
        user=user, kind=ProfileEntry.Kind.EXPERIENCE, org="Contoso Analytics", title="Intern"
    )
    job = job_for(user)
    fake = FakeExa()
    page = find(signed_in, job, fake)

    queries = [b["query"] for b in fake.bodies]
    assert len(queries) == 5 and all(b["category"] == "people" for b in fake.bodies)
    assert all(b["numResults"] == 10 for b in fake.bodies)
    assert "people who work at Northwind Labs and studied at EIT Ranchi" in queries
    assert "recruiters and talent acquisition at Northwind Labs in Bengaluru" in queries
    assert "founders, engineering managers and tech leads at Northwind Labs" in queries
    assert "people who work at Northwind Labs in Bengaluru" in queries
    alumni_ask = next(b for b in fake.bodies if "studied at" in b["query"])
    assert alumni_ask["contents"]["highlights"]["query"] == "studied at EIT Ranchi"

    rows = list(ReferrerCandidate.objects.filter(user=user, job=job).order_by("rank"))
    names = [r.full_name for r in rows]
    assert names == [
        "Kabir Alum", "Meera Alum", "Rohan Senior", "Tara Newer", "Rita Recruiter",
        "Lena Founder", "Mia Manager", "Far Away", "Priya Designer",
    ]  # fmt: skip
    assert "Left Already" not in page and "Else Where" not in page
    assert all(r.provider == "exa" for r in rows)
    kabir, _meera, rohan, _tara, rita = rows[:5]
    assert kabir.alumni and "From EIT Ranchi" in kabir.reasons
    assert rohan.bucket == "tenure_same_role"
    assert "Same role" in rohan.reasons and "Senior" in rohan.reasons
    assert "Also worked at Contoso Analytics" in rohan.reasons
    assert rita.bucket == "hr_city" and "Recruiter · Bengaluru" in rita.reasons
    assert rita.linkedin_url == "" and rita.profile_url == "https://people.example.com/rita"
    assert kabir.linkedin_url == "https://www.linkedin.com/in/fixture-person-2"
    assert "Open profile" in page and "Open LinkedIn" in page
    assert "Found 9 people at Northwind Labs. 4 free searches left today." in page
    assert "found by searching the web" in page
    assert "9 people at Northwind Labs. Start with the first few under each heading." in page
    assert "Page 1 of" not in page  # 9 fit on one page
    headings = [
        "From EIT Ranchi", "Same role", "Recruiters and HR", "Founders, leaders and managers",
        "Others at Northwind Labs",
    ]  # fmt: skip
    places = [page.index(f'aria-label="{h}"') for h in headings]
    assert places == sorted(places)
    assert page.index("Rita Recruiter") < page.index("Far Away") < page.index("Lena Founder")

    search = ReferrerSearch.objects.get(user=user, job=job)
    assert search.provider == "exa" and search.cost_usd_micros == 35_000


def test_finding_more_looks_further_adds_new_people_and_keeps_everyone(
    signed_in: Client, user: User
) -> None:
    with_college(user)
    job = job_for(user)
    find(signed_in, job, FakeExa())
    first = set(
        ReferrerCandidate.objects.filter(user=user, job=job).values_list("full_name", flat=True)
    )
    assert len(first) == 9
    fake = FakeExa()
    page = find(signed_in, job, fake)
    assert all(b["numResults"] == 20 for b in fake.bodies)
    newest = ReferrerSearch.objects.filter(user=user, job=job).latest("created_at")
    assert set(newest.candidates.values_list("full_name", flat=True)) == {"Neel Newhire"}
    shown = {c.full_name for c in services.visible(user, job)}
    assert shown == first | {"Neel Newhire"}
    assert "Found 1 more person at Northwind Labs. 3 free searches left today." in page
    assert "Find more people" in page and "Everyone already on the list stays." in page

    page = find(signed_in, job, FakeExa())
    assert "We found nobody new at Northwind Labs." in page
    assert len(services.visible(user, job)) == 10


# --- Before saying nobody's there (delta 2026-12-09) ---


class Same(FakeExa):
    """Answers every search with the same results."""

    def __init__(self, results: list[dict[str, Any]]) -> None:
        super().__init__()
        self.results = results

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": self.results, "costDollars": {"total": 0.007}})


def test_a_company_named_by_its_website_finds_people_who_write_its_name(
    signed_in: Client, user: User
) -> None:
    """A job at "Parsewave.ai" found nobody whose profile said "Parsewave" unless Find
    HR emails had run first and saved the company's site on the job."""
    job = job_for(user, company="Parsewave.ai")
    fake = Same(
        [
            person(1, "Asha Verma", "Software Engineer", company="Parsewave"),
            person(2, "Ravi Rao", "Technical Recruiter", company="Parsewave Inc."),
            person(3, "Else Where", "Software Engineer", company="Paramount"),
        ]
    )
    page = find(signed_in, job, fake)
    assert "Found 2 people at Parsewave.ai." in page
    found = ReferrerCandidate.objects.filter(user=user, job=job)
    assert {r.full_name for r in found} == {"Asha Verma", "Ravi Rao"}
    job.refresh_from_db()
    assert job.company_domain == "parsewave.ai"  # kept for Find HR emails too
    # LinkedIn's own search looks for the name its people write.
    assert "keywords=Parsewave+recruiter" in page


def test_nobody_there_now_says_what_exa_returned_and_the_first_search_is_free(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    fake = Same(
        [
            person(1, "Else Where", "Software Engineer", company="Contoso Analytics"),
            person(2, "Left Already", "Software Engineer", end="2024-05"),
        ]
    )
    page = find(signed_in, job, fake)
    returned = services.EXA_NONE_NOW.format(company="Northwind Labs", profiles="2 public profiles")
    assert escape(returned) in page
    assert escape(services.EXA_TRY_LINKEDIN) in page
    assert escape(f"{services.EXA_NOT_COUNTED} 5 free searches left today.") in page
    assert services.exa_left_today(user) == 5
    assert "Sign in to LinkedIn in this browser first" in page
    # Looking again looks further down the results, and counts.
    fake = Same([])
    page = find(signed_in, job, fake)
    assert fake.bodies and all(b["numResults"] == 20 for b in fake.bodies)
    assert escape(services.EXA_NOTHING.format(company="Northwind Labs")) in page
    assert escape(services.EXA_NOT_COUNTED) not in page
    assert "4 free searches left today." in page


def test_five_searches_a_day_then_none(signed_in: Client, user: User) -> None:
    job = job_for(user)
    for _ in range(5):
        ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    fake = FakeExa()
    page = find(signed_in, job, fake)
    assert not fake.bodies
    assert "used today&#x27;s free people searches" in page


def test_admins_have_no_daily_limit(signed_in: Client, user: User) -> None:
    User.objects.filter(pk=user.pk).update(is_staff=True)
    job = job_for(user)
    for _ in range(6):
        ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    page = find(signed_in, job, FakeExa())
    # No college on the profile, so no alumni search: everyone else is still found.
    assert "Found 7 people" in page and "left today" not in page


def test_the_monthly_budget_stops_every_search(signed_in: Client, user: User) -> None:
    job = job_for(user)
    ReferrerSearch.objects.create(
        user=user, job=job, company_domain="", provider="exa", cost_usd_micros=9_000_000
    )
    fake = FakeExa()
    page = find(signed_in, job, fake)
    assert not fake.bodies
    assert "free people searches are used up for this month" in page
    assert services.exa_left_today(user) == ratelimit.EXA_PEOPLE.max_hits  # nothing was searched
    assert services.exa_spent_micros(timezone.now()) == 9_000_000


def test_if_every_search_fails_the_daily_search_is_given_back(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    page = find(signed_in, job, FakeExa(fail=500))
    assert "People search didn&#x27;t answer. Try again in a minute." in page
    assert services.exa_left_today(user) == 5
    assert not ReferrerCandidate.objects.filter(user=user).exists()


def test_without_an_exa_key_nothing_changes(settings: Any, user: User) -> None:
    settings.EXA_API_KEY = ""
    assert services.source(user) == ""


def stored(user: User, job: Job, counts: dict[str, int]) -> list[ReferrerCandidate]:
    """People already found for the job, made up: `counts` by kind."""
    search = ReferrerSearch.objects.create(
        user=user, job=job, company_domain="", steps={"kind": "find"}, provider="exa"
    )
    kinds: dict[str, dict[str, Any]] = {
        "same": {"bucket": "same_role", "job_title": "Software Engineer"},
        "hr": {"bucket": "longest", "role": "recruiting", "job_title": "Recruiter"},
        "lead": {"bucket": "longest", "title_levels": ["cxo"], "job_title": "Co-founder"},
        "other": {"bucket": "longest", "job_title": "Designer"},
    }
    rows = [
        ReferrerCandidate(
            search=search,
            user=user,
            job=job,
            provider="exa",
            provider_person_id=f"{kind}-{n}",
            full_name=f"{kind.title()} Person{chr(65 + n)}",
            rank=n,
            **kinds[kind],
        )
        for kind, count in counts.items()
        for n in range(count)
    ]
    return ReferrerCandidate.objects.bulk_create(rows)


def names_on(page: str) -> set[str]:
    return {
        name
        for name in (
            f"{k} Person{chr(65 + n)}" for k in ("Same", "Hr", "Lead", "Other") for n in range(20)
        )
        if f'<p class="font-medium">{name}</p>' in page
    }


def test_the_best_20_show_10_a_page_and_the_rest_wait_in_reserve(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    stored(user, job, {"same": 18, "hr": 4, "lead": 4, "other": 4})  # 30 found
    first = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    second = signed_in.get(f"/jobs/{job.id}/referrers?page=2").content.decode()
    one, two = names_on(first), names_on(second)
    assert len(one) == 10 and len(two) == 10 and not one & two
    assert "20 people at Northwind Labs, 10 a page: this is page 1 of 2." in first
    assert "Next 10 →" in first and "← Best 10" in second
    # Each page mixes the headings: not just the 18 engineers.
    assert {"Hr PersonA", "Lead PersonA", "Other PersonA"} <= one
    assert {"Hr PersonC", "Lead PersonC", "Other PersonB"} <= two
    assert "Find more people" not in first  # 20 is the most the card shows
    shown = services.shortlist(user, job)
    assert len(shown.shown) == 20 and shown.reserve == 10

    # Someone on page 2 left: the next one in reserve moves up, for free, and the card
    # stays on page 2.
    gone = ReferrerCandidate.objects.get(user=user, job=job, full_name="Lead PersonC")
    page = signed_in.post(
        f"/jobs/{job.id}/referrers/{gone.id}/status", {"status": "left", "page": "2"}
    ).content.decode()
    assert "page 2 of 2" in page and "Lead PersonC</span> left the company." in page
    assert "Lead PersonD" in names_on(page)
    assert "Replace" not in page  # nothing to search for: the reserve covers it
    assert len(services.shortlist(user, job).shown) == 20


def test_notes_are_written_only_for_the_20_on_the_card(signed_in: Client, user: User) -> None:
    job = job_for(user)
    stored(user, job, {"same": 25, "hr": 3})
    asked: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        asked.extend(p["id"] for p in json.loads(request.content)["people"])
        return _notes_reply(request)

    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{AI}/v1/outreach/people").mock(side_effect=reply)
        signed_in.post(f"/jobs/{job.id}/referrers/notes")
    shown = {str(c.id) for c in services.shortlist(user, job).shown}
    assert len(asked) == 20 and set(asked) == shown


def test_a_person_being_worked_with_stays_even_past_20(signed_in: Client, user: User) -> None:
    job = job_for(user)
    rows = stored(user, job, {"same": 30})
    late = rows[-1]  # 30th: in reserve
    ReferrerCandidate.objects.filter(pk=late.pk).update(status="request_sent")
    shown = services.shortlist(user, job).shown
    assert late.id in {c.id for c in shown} and len(shown) == 21


# --- The user's own Exa key, once the free searches are used (delta 2026-12-08) ---

OWN_KEY = "exa-own-key-not-real-9876"


def own_key(user: User) -> None:
    keys.save(user, "exa", OWN_KEY, now=timezone.now())


def test_after_the_free_searches_your_own_exa_key_keeps_going(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    for _ in range(5):
        ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Add your free Exa key (2 minutes)" in page and "/keys/exa?next=" in page
    own_key(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Add your free Exa key" not in page
    assert "so searches now use your own Exa key." in page
    fake = FakeExa(key=OWN_KEY)  # it checks every search carries the user's key
    page = find(signed_in, job, fake)
    assert fake.bodies and "This search used your own Exa key." in page
    search = ReferrerSearch.objects.get(user=user, job=job)
    assert search.provider == services.EXA_OWN
    assert services.exa_spent_micros(timezone.now()) == 0  # not on Shortlist's budget


def test_shortlists_free_searches_come_first(signed_in: Client, user: User) -> None:
    own_key(user)
    job = job_for(user)
    fake = FakeExa()  # Shortlist's key
    page = find(signed_in, job, fake)
    assert fake.bodies and "This search used your own Exa key." not in page
    assert services.exa_left_today(user) == 4
    assert ReferrerSearch.objects.get(user=user, job=job).provider == services.EXA


def test_when_shortlists_budget_is_used_your_own_key_still_works(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    ReferrerSearch.objects.create(
        user=user, job=job, company_domain="", provider="exa", cost_usd_micros=9_000_000
    )
    own_key(user)
    fake = FakeExa(key=OWN_KEY)
    page = find(signed_in, job, fake)
    assert fake.bodies and "This search used your own Exa key." in page
    assert services.exa_left_today(user) == 5  # the free share wasn't touched


def test_an_own_key_exa_refuses_is_set_aside(signed_in: Client, user: User) -> None:
    job = job_for(user)
    for _ in range(5):
        ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    own_key(user)
    page = find(signed_in, job, FakeExa(key=OWN_KEY, fail=401))
    assert escape(services.EXA_OWN_REFUSED) in page
    assert ApiCredential.objects.get(user=user, provider="exa").status == "invalid"
    assert "Add your free Exa key (2 minutes)" in signed_in.get(f"/jobs/{job.id}").content.decode()


def test_an_own_key_out_of_credit_waits_for_the_1st(signed_in: Client, user: User) -> None:
    job = job_for(user)
    for _ in range(5):
        ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    own_key(user)
    page = find(signed_in, job, FakeExa(key=OWN_KEY, fail=402))
    assert escape(services.EXA_OWN_USED_UP) in page
    credential = ApiCredential.objects.get(user=user, provider="exa")
    assert credential.status == "quota_exhausted"
    fake = FakeExa(key=OWN_KEY)
    find(signed_in, job, fake)
    assert not fake.bodies  # set aside for the rest of the month
    # Next month, it's tried again.
    ApiCredential.objects.filter(pk=credential.pk).update(
        credits_checked_at=timezone.now() - timedelta(days=40)
    )
    find(signed_in, job, fake)
    assert fake.bodies
    credential.refresh_from_db()
    assert credential.status == "ok"


# --- Shortlist's budget, shared out day by day (delta 2026-12-09) ---


def test_shortlists_budget_is_shared_out_day_by_day(user: User) -> None:
    job = job_for(user)
    now = datetime(2026, 12, 10, 12, tzinfo=UTC)  # 22 days left, today included

    def spent(on: datetime, micros: int) -> None:
        row = ReferrerSearch.objects.create(
            user=user, job=job, company_domain="", provider="exa", cost_usd_micros=micros
        )
        ReferrerSearch.objects.filter(pk=row.pk).update(created_at=on)

    spent(now - timedelta(days=1), 2_000_000)  # yesterday's spending doesn't stop today
    assert services.exa_spent_out(now) == ""
    # Today may spend twice its share of what's left: 2 x $7 / 22 days, about $0.64.
    spent(now, 600_000)
    assert services.exa_spent_out(now) == ""
    spent(now, 100_000)
    assert services.exa_spent_out(now) == services.TODAY_SPENT
    assert not services.exa_budget_left(now)
    message = services.exa_spent_message(now, month=services.EXA_MONTH, today=services.EXA_TODAY)
    assert message == services.EXA_TODAY
    # Tomorrow has a share again; searches on users' own keys never count.
    assert services.exa_spent_out(now + timedelta(days=1)) == ""
    own_row = ReferrerSearch.objects.create(
        user=user, job=job, company_domain="", provider="exa_own", cost_usd_micros=9_000_000
    )
    ReferrerSearch.objects.filter(pk=own_row.pk).update(created_at=now + timedelta(days=1))
    assert services.exa_spent_out(now + timedelta(days=1)) == ""
    # The month's budget spent: that's what the user is told.
    spent(now - timedelta(days=2), 7_000_000)
    assert services.exa_spent_out(now + timedelta(days=1)) == services.MONTH_SPENT
    # A new month starts afresh.
    assert services.exa_spent_out(datetime(2027, 1, 1, 1, tzinfo=UTC)) == ""


def test_a_second_click_while_searching_waits(signed_in: Client, user: User) -> None:
    job = job_for(user)
    fake = FakeExa()
    with locks.held("referrers", user.pk, job.pk):  # the first click's search
        page = find(signed_in, job, fake)
    assert escape(services.ALREADY_RUNNING) in page
    assert not fake.bodies and services.exa_left_today(user) == 5


def test_no_transaction_is_open_while_exa_answers(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transaction holds a pooled connection; Exa takes seconds. The test's own
    transaction is the baseline: the search opens none of its own around the asks."""
    job = job_for(user)
    baseline, depths = len(connection.savepoint_ids), []
    real = services._run_asks

    def asks(*args: Any, **kwargs: Any) -> Any:
        depths.append(len(connection.savepoint_ids))
        return real(*args, **kwargs)

    monkeypatch.setattr(services, "_run_asks", asks)
    find(signed_in, job, FakeExa())
    assert depths == [baseline]
    assert ReferrerCandidate.objects.filter(user=user, job=job).exists()  # still saved
