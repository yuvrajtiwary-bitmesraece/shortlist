"""Referrers without a PDL key (delta 2026-12-08): Shortlist's own Exa key searches
public profiles, a few searches a day per user inside a monthly budget, and keeps
everyone who works at the company now. Exa is mocked with respx; every person here is
made up. Needs Postgres (CI)."""

import json
from typing import Any

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.jobs.models import Job
from shortlist.profiles.models import Profile, ProfileEntry
from shortlist.profiles.services import get_profile
from shortlist.referrers import exa, services
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch

from .test_referrers import job_for, with_key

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

    def __init__(self, *, fail: int | None = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        assert request.headers["x-api-key"] == KEY
        if self.fail:
            return httpx.Response(self.fail, json={"error": "nope"})
        query = body["query"]
        results = (
            ALUMNI
            if "studied at" in query
            else MANAGERS
            if "managers" in query
            else LEADERS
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


def test_without_a_pdl_key_the_card_offers_free_people_search(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Free: 5 of 5 searches left today." in page
    assert "Find people at Northwind Labs" in page
    assert "Everyone Shortlist can find at Northwind Labs" in page
    assert "Sample people" not in page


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
    assert len(queries) == 6 and all(b["category"] == "people" for b in fake.bodies)
    assert all(b["numResults"] == 10 for b in fake.bodies)
    assert "people who work at Northwind Labs and studied at EIT Ranchi" in queries
    assert "recruiters and talent acquisition at Northwind Labs in Bengaluru" in queries
    assert "founders and leaders at Northwind Labs" in queries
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
    assert "9 people at Northwind Labs, under 5 headings." in page
    headings = [
        "From EIT Ranchi", "Same role", "Recruiters and HR", "Founders, leaders and managers",
        "Others at Northwind Labs",
    ]  # fmt: skip
    places = [page.index(f'aria-label="{h}"') for h in headings]
    assert places == sorted(places)
    assert page.index("Rita Recruiter") < page.index("Far Away") < page.index("Lena Founder")

    search = ReferrerSearch.objects.get(user=user, job=job)
    assert search.provider == "exa" and search.cost_usd_micros == 42_000
    assert search.credits_used == 0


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
    assert services.exa_spent_micros(timezone.now()) == 9_000_000


def test_if_every_search_fails_the_daily_search_is_given_back(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    page = find(signed_in, job, FakeExa(fail=500))
    assert "People search didn&#x27;t answer. Try again in a minute." in page
    assert services.exa_left_today(user) == 5
    assert not ReferrerCandidate.objects.filter(user=user).exists()


def test_a_working_pdl_key_still_comes_first(user: User) -> None:
    assert services.source(user) == "exa"
    with_key(user)
    assert services.source(user) == "pdl"


def test_without_an_exa_key_nothing_changes(settings: Any, user: User) -> None:
    settings.EXA_API_KEY = ""
    assert services.source(user) == ""
