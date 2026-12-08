"""Referrers (spec 3.9): finding people with the user's own PDL key (≤ 5 credits),
caching, Find more people, status buttons, Left and Replace, per-person notes from the AI
service, sample cards without a key, failures, and who can see what. PDL and the AI
service are mocked with respx. Needs Postgres (CI)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers import services
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.views import NOTES_FAILED

from .test_jobs import AI, PARSED, add

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "pdl"
PDL = "https://api.peopledatalabs.com/v5"
KEY = "pdl-test-key-not-real-1234abcd"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


MEERA, ROHAN, ARJUN = fixture("person_search.json")["data"]


def engineer(n: int) -> dict[str, Any]:
    return {
        **ROHAN,
        "id": f"FIXTUREeng{n:014d}_0000",
        "full_name": f"engineer number{n}",
        "job_title": "software engineer",
        "job_title_levels": [],
        "job_start_date": "2025-01",
        "linkedin_url": f"linkedin.com/in/engineer-{n}-fixture",
    }


class FakePDL:
    """Person Search that answers by step and, like PDL, honours `size` and `must_not`."""

    def __init__(self, replies: dict[str, list[dict[str, Any]]], left: int = 95) -> None:
        self.replies = replies
        self.left = left
        self.bodies: list[dict[str, Any]] = []

    @staticmethod
    def step(query: dict[str, Any]) -> str:
        text = json.dumps(query)
        if "education.school.name" in text:
            return "alumni"
        if "location_locality" in text:
            return "hr"
        if "job_title_levels" in text:
            return "same_role"
        if "job_title_sub_role" in text:
            return "tenure"
        return "rest"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        shown: set[str] = set()
        for clause in body["query"]["bool"].get("must_not", []):
            shown |= set(clause["terms"]["id"])
        people = [p for p in self.replies.get(self.step(body["query"]), []) if p["id"] not in shown]
        people = people[: body["size"]]
        self.left -= len(people)
        return httpx.Response(
            200,
            json={"status": 200, "data": people, "total": len(people)},
            headers={"x-totallimit-remaining": str(self.left)},
        )

    @property
    def sizes(self) -> list[int]:
        return [b["size"] for b in self.bodies]


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.referrers@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.referrers@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def job_for(user: User, **changes: Any) -> Job:
    job = add(user).job
    parsed = {**PARSED, "location": "Bengaluru, Karnataka"}
    Job.objects.filter(pk=job.pk).update(parsed=parsed, **{"company": "Northwind Labs", **changes})
    job.refresh_from_db()
    return job


def with_key(user: User, *, college: bool = True) -> None:
    keys.save(user, "pdl", KEY, credits_left=None, now=timezone.now())
    if college:
        profile = get_profile(user)
        Profile.objects.filter(pk=profile.pk).update(
            college_name="EIT Ranchi",
            college_canonical="example institute of technology",
            college_linkedin_url="https://www.linkedin.com/school/example-institute-fixture",
        )


FULL = {"alumni": [MEERA], "tenure": [ROHAN], "same_role": [engineer(n) for n in range(1, 9)]}


def find(client: Client, job: Job, fake: FakePDL) -> tuple[str, respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        cleaner = mock.get(f"{PDL}/company/clean").respond(json=fixture("company_clean.json"))
        mock.post(f"{PDL}/person/search").mock(side_effect=fake)
        response = client.post(f"/jobs/{job.id}/referrers/find")
    assert response.status_code == 200
    return response.content.decode(), cleaner


# --- Finding people ---


def test_finding_people_spends_at_most_five_credits(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    fake = FakePDL(FULL)
    page, cleaner = find(signed_in, job, fake)

    assert cleaner.call_count == 1  # the free company cleaner, once
    job.refresh_from_db()
    assert job.company_domain == "northwind.example"
    assert job.company_linkedin_url == "https://www.linkedin.com/company/northwind-labs-fixture"
    # Alumni (up to 3), then 3+ years in the role, then the role: each asks for what's left.
    assert fake.sizes == [3, 4, 3]
    website = {"term": {"job_company_website": "northwind.example"}}
    assert all(b["query"]["bool"]["must"][0] == website for b in fake.bodies)
    people = list(ReferrerCandidate.objects.filter(user=user, job=job).order_by("rank"))
    assert len(people) == 5
    assert [p.bucket for p in people] == ["alumni", "tenure_same_role"] + ["same_role"] * 3
    meera = people[0]
    assert meera.full_name == "Meera Iyer" and meera.job_title == "Senior Software Engineer"
    assert meera.alumni and "From EIT Ranchi" in meera.reasons and "Same role" in meera.reasons
    assert meera.linkedin_url == "https://www.linkedin.com/in/meera-iyer-fixture"
    search = ReferrerSearch.objects.get(user=user, job=job)
    assert search.credits_used == 5 and search.kind == "find"
    assert [s["returned"] for s in search.steps["steps"]] == [1, 1, 3]
    assert keys.used(user.pk, "pdl", timezone.now()) == 5
    assert ApiCredential.objects.get(user=user).credits_left == 90
    assert "Found 5 people at Northwind Labs. Used 5 credits; 90 left this month." in page
    assert "Meera Iyer" in page and "From EIT Ranchi" in page
    assert "https://www.linkedin.com/in/meera-iyer-fixture" in page
    assert "Writing a note for each person" in page  # the notes come in the next request


def test_only_what_the_card_needs_is_stored(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    find(signed_in, job, FakePDL(FULL))
    fields = {f.name for f in ReferrerCandidate._meta.get_fields()}
    assert not {"email", "emails", "phone", "phone_numbers", "location", "education"} & fields
    meera = ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA["id"])
    assert meera.alumni and meera.company_domain == "northwind.example"


def test_the_card_is_cached_and_reloading_costs_nothing(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    find(signed_in, job, FakePDL(FULL))
    with respx.mock(assert_all_called=False) as mock:
        search = mock.post(f"{PDL}/person/search").respond(json={"data": []})
        cleaner = mock.get(f"{PDL}/company/clean").respond(json={})
        mock.post(f"{AI}/v1/outreach/people").respond(500)
        card = signed_in.get(f"/jobs/{job.id}/referrers")
        detail = signed_in.get(f"/jobs/{job.id}")
    assert not search.called and not cleaner.called
    assert "Meera Iyer" in card.content.decode() and "Meera Iyer" in detail.content.decode()
    assert keys.used(user.pk, "pdl", timezone.now()) == 5


def test_finding_more_adds_new_people_and_keeps_everyone(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    fake = FakePDL(FULL)
    find(signed_in, job, fake)
    first = {p.provider_person_id for p in ReferrerCandidate.objects.filter(user=user, job=job)}
    meera = ReferrerCandidate.objects.get(user=user, job=job, provider_person_id=MEERA["id"])
    services.set_status(meera, ReferrerCandidate.Status.REQUEST_SENT)
    before = len(fake.bodies)
    page, cleaner = find(signed_in, job, fake)
    assert cleaner.call_count == 0  # the website is saved on the job now
    for body in fake.bodies[before:]:
        excluded = set(body["query"]["bool"]["must_not"][0]["terms"]["id"])
        assert first <= excluded
    shown = [p.provider_person_id for p in services.visible(user, job)]
    assert first <= set(shown)  # finding more never takes anyone away
    assert MEERA["id"] in shown and ROHAN["id"] in shown
    # The first 5, plus 5 new people: engineers 4 to 8 (1 to 3 were shown already).
    assert len(shown) == 10 and engineer(4)["id"] in shown and engineer(8)["id"] in shown
    assert "Find more people" in page


def test_finding_more_asks_first(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    page, _ = find(signed_in, job, FakePDL(FULL))
    assert 'hx-confirm="Find 5 more people at Northwind Labs? This uses up to 5 credits.' in page
    assert "Up to 5 people at a time at Northwind Labs" in page


def test_fewer_than_five_shows_them_with_the_free_links(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    page, _ = find(signed_in, job, FakePDL({"alumni": [MEERA]}))
    assert ReferrerCandidate.objects.filter(user=user, job=job).count() == 1
    assert "PDL found only 1 person at Northwind Labs who match. Used 1 credit; 94 left" in page
    assert "Free LinkedIn searches" in page and "Northwind Labs recruiters" in page


def test_a_company_pdl_doesnt_know_spends_nothing(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PDL}/company/clean").respond(404, json=fixture("error_404.json"))
        search = mock.post(f"{PDL}/person/search").respond(json={"data": []})
        page = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert not search.called
    assert "PDL doesn&#x27;t know Northwind Labs" in page
    assert not ReferrerSearch.objects.exists()


def test_a_job_without_a_company_cant_be_searched(signed_in: Client, user: User) -> None:
    job = job_for(user, company="")
    Job.objects.filter(pk=job.pk).update(parsed={**PARSED, "company": ""})
    with_key(user)
    with respx.mock(assert_all_called=False) as mock:
        cleaner = mock.get(f"{PDL}/company/clean").respond(json={})
        page = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert not cleaner.called and services.NO_COMPANY.replace("'", "&#x27;") in page


def test_never_more_than_the_credits_left(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    ApiCredential.objects.filter(user=user).update(
        credits_left=2, credits_checked_at=timezone.now()
    )
    fake = FakePDL(FULL)
    find(signed_in, job, fake)
    assert fake.sizes == [2, 1]
    assert ReferrerCandidate.objects.filter(user=user, job=job).count() == 2


# --- Failures ---


def test_a_refused_key_is_marked_and_asked_for_again(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PDL}/company/clean").respond(json=fixture("company_clean.json"))
        mock.post(f"{PDL}/person/search").respond(401, json=fixture("error_401.json"))
        page = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert ApiCredential.objects.get(user=user).status == "invalid"
    assert "PDL didn&#x27;t accept your key." in page
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "PDL stopped accepting your key." in card and "Sample people." in card


def test_used_up_credits_turn_the_buttons_off(signed_in: Client, user: User) -> None:
    job = job_for(user)
    with_key(user)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PDL}/company/clean").respond(json=fixture("company_clean.json"))
        mock.post(f"{PDL}/person/search").respond(402, json=fixture("error_402.json"))
        page = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    credential = ApiCredential.objects.get(user=user)
    assert credential.status == "quota_exhausted" and credential.credits_left == 0
    assert "Your PDL credits for this month are used up." in page
    with respx.mock(assert_all_called=False) as mock:
        search = mock.post(f"{PDL}/person/search").respond(json={"data": []})
        again = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert not search.called and "used up" in again


def test_pdl_busy_twice_says_try_again(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shortlist.referrers import pdl

    monkeypatch.setattr(pdl.time, "sleep", lambda _s: None)
    job = job_for(user)
    with_key(user)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PDL}/company/clean").respond(json=fixture("company_clean.json"))
        search = mock.post(f"{PDL}/person/search").respond(429, json=fixture("error_429.json"))
        page = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert search.call_count == 2 and "PDL is busy. Try again in a minute." in page
    assert ApiCredential.objects.get(user=user).status == "ok"


# --- Status buttons, Left and Replace ---


def _found(client: Client, user: User) -> tuple[Job, FakePDL]:
    job = job_for(user)
    with_key(user)
    fake = FakePDL(FULL)
    find(client, job, fake)
    return job, fake


def test_request_sent_then_accepted_then_the_referral_request(
    signed_in: Client, user: User
) -> None:
    job, _ = _found(signed_in, user)
    meera = ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA["id"])
    OutreachDraft.objects.create(
        user=user,
        job=job,
        kind=OutreachDraft.Kind.REFERRAL_REQUEST,
        candidate_id=meera.id,
        body="Hi Meera, could you refer me?",
        meta={"basis": "x"},
    )
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"
    assert "Request sent" in signed_in.post(url, {"status": "request_sent"}).content.decode()
    meera.refresh_from_db()
    assert meera.status == "request_sent" and meera.status_changed_at is not None
    page = signed_in.post(url, {"status": "accepted"}).content.decode()
    assert "Copy referral request" in page and "Hi Meera, could you refer me?" in page
    bad = signed_in.post(url, {"status": "referred"}).content.decode()
    assert "That isn&#x27;t a status we know." in bad
    meera.refresh_from_db()
    assert meera.status == "accepted"


def test_left_then_replace_uses_one_credit(signed_in: Client, user: User) -> None:
    job, fake = _found(signed_in, user)
    rohan = ReferrerCandidate.objects.get(user=user, provider_person_id=ROHAN["id"])
    replace = f"/jobs/{job.id}/referrers/{rohan.id}/replace"
    with respx.mock(assert_all_called=False) as mock:
        search = mock.post(f"{PDL}/person/search").respond(json={"data": []})
        early = signed_in.post(replace).content.decode()
    assert not search.called and "Mark them as having left the company first." in early

    page = signed_in.post(
        f"/jobs/{job.id}/referrers/{rohan.id}/status", {"status": "left"}
    ).content.decode()
    assert "left the company." in page and "Replace (1 credit)" in page
    before = len(fake.bodies)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{PDL}/person/search").mock(side_effect=fake)
        page = signed_in.post(replace).content.decode()
    assert {b["size"] for b in fake.bodies[before:]} == {1}
    assert sum(1 for _ in fake.bodies[before:]) >= 1
    latest = ReferrerSearch.objects.filter(user=user, job=job).order_by("-created_at").first()
    assert latest is not None and latest.kind == "replace" and latest.credits_used == 1
    shown = services.visible(user, job)
    assert len([p for p in shown if p.status != "left"]) == 5
    assert keys.used(user.pk, "pdl", timezone.now()) == 6


# --- Per-person notes (AI service) ---


def _notes_reply(request: httpx.Request) -> httpx.Response:
    people = json.loads(request.content)["people"]
    return httpx.Response(
        200,
        json={
            "notes": [
                {
                    "id": p["id"],
                    "connection_note": {
                        "body": f"Hi {p['first_name'] or 'there'}, I've applied to Northwind Labs.",
                        "char_count": 40,
                        "char_limit": 200,
                        "premium": False,
                        "shortened": [],
                    },
                    "referral_request": {
                        "body": f"Hi {p['first_name'] or 'there'}, please refer me."
                    },
                }
                for p in people
            ]
        },
    )


def test_each_person_gets_a_note_with_their_name(signed_in: Client, user: User) -> None:
    job, _ = _found(signed_in, user)
    with respx.mock:
        route = respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_notes_reply)
        page = signed_in.post(f"/jobs/{job.id}/referrers/notes").content.decode()
    sent = json.loads(route.calls.last.request.content)
    # Only an id, a first name and which messages are wanted leave web per person.
    assert all(set(p) == {"id", "first_name", "kinds"} for p in sent["people"])
    assert all(p["kinds"] == ["connection_note", "referral_request"] for p in sent["people"])
    assert {p["first_name"] for p in sent["people"]} >= {"Meera", "Rohan"}
    assert "Hi Meera, I&#x27;ve applied to Northwind Labs." in page and "Copy note" in page
    assert "Writing a note for each person" not in page
    meera = ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA["id"])
    kinds = OutreachDraft.objects.filter(user=user, candidate_id=meera.id).values_list(
        "kind", flat=True
    )
    assert sorted(kinds) == ["connection_note", "referral_request"]
    # Up to date now: the card doesn't ask again.
    assert "Writing a note" not in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()


def test_new_templates_make_new_notes(signed_in: Client, user: User) -> None:
    job, _ = _found(signed_in, user)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_notes_reply)
        signed_in.post(f"/jobs/{job.id}/referrers/notes")
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(
        templates={"connection_note": "Hello {first_name}! {brief}"}
    )
    assert (
        "Writing a note for each person"
        in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    )


def test_a_failed_note_offers_no_loop(signed_in: Client, user: User) -> None:
    job, _ = _found(signed_in, user)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").respond(503)
        page = signed_in.post(f"/jobs/{job.id}/referrers/notes").content.decode()
    assert NOTES_FAILED.replace("'", "&#x27;") in page and 'hx-trigger="load"' not in page
    assert not OutreachDraft.objects.filter(user=user, candidate_id__isnull=False).exists()


# --- Without a key; who sees what ---


def test_without_a_key_the_card_shows_labelled_samples(signed_in: Client, user: User) -> None:
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Sample people. Add your free PDL key to see real people at Northwind Labs." in page
    assert "Example Corp" in page and "Add your free PDL key (2 minutes)" in page
    assert f"/keys/pdl?next=%2Fjobs%2F{job.id}%23referrers" in page
    with respx.mock(assert_all_called=False) as mock:
        search = mock.post(f"{PDL}/person/search").respond(json={"data": []})
        response = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert not search.called and "Add your free PDL key first." in response


def test_nobody_sees_or_changes_another_users_referrers(
    client: Client, user: User, other: User
) -> None:
    client.force_login(user)
    job, _ = _found(client, user)
    meera = ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA["id"])
    client.force_login(other)
    # Not their job at all.
    assert client.get(f"/jobs/{job.id}/referrers").status_code == 404
    assert client.post(f"/jobs/{job.id}/referrers/find").status_code == 404
    # Even with the same job in their inbox, my people aren't theirs.
    UserJob.objects.create(user=other, job=job, origin=UserJob.Origin.PASTE)
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"
    assert client.post(url, {"status": "left"}).status_code == 404
    assert client.post(f"/jobs/{job.id}/referrers/{meera.id}/replace").status_code == 404
    page = client.get(f"/jobs/{job.id}/referrers").content.decode()
    # They have no key, so they see the labelled samples (one of which is also called
    # Meera Iyer), never my real record.
    assert "Sample people." in page
    assert str(meera.id) not in page and "meera-iyer-fixture" not in page
    meera.refresh_from_db()
    assert meera.status == "shown"


def test_referrer_actions_need_sign_in_and_post(client: Client, user: User) -> None:
    job = job_for(user)
    assert client.get(f"/jobs/{job.id}/referrers").status_code == 302
    client.force_login(user)
    assert client.get(f"/jobs/{job.id}/referrers/find").status_code == 405
