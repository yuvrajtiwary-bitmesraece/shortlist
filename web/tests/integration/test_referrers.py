# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Referrers (spec 3.9): the card for people already found, status buttons, Left, per-
person notes from the AI service, sample cards when no people search is available, and
who can see what. Finding people with Exa is in test_referrers_exa.py. The AI service is
mocked with respx; every person here is made up. Needs Postgres (CI)."""

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.emails.models import EmailContact
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers import notes, services
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.views import NOTES_FAILED
from shortlist.tracker import services as tracker

from .test_jobs import AI, PARSED, add

pytestmark = pytest.mark.django_db

DOMAIN = "northwind.example"
MEERA = "person-meera"
ROHAN = "person-rohan"


@pytest.fixture(autouse=True)
def no_exa_key(settings: Any) -> None:
    settings.EXA_API_KEY = ""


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


def found(user: User, job: Job) -> tuple[ReferrerCandidate, ReferrerCandidate]:
    """People a search found at Northwind Labs, stored as Exa's search stores them: Meera
    (an alum), Rohan (long in the role) and three engineers. The job's company domain is
    known."""
    Job.objects.filter(pk=job.pk).update(company_domain=DOMAIN)
    job.refresh_from_db()
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(college_name="EIT Ranchi")
    search = ReferrerSearch.objects.create(
        user=user, job=job, company_domain=DOMAIN, steps={"kind": "find"}, provider="exa"
    )
    common: dict[str, Any] = {"search": search, "user": user, "job": job, "provider": "exa"}
    people = [
        ReferrerCandidate(
            **common,
            provider_person_id=MEERA,
            full_name="Meera Iyer",
            job_title="Senior Software Engineer",
            title_levels=["senior"],
            role="software",
            alumni=True,
            linkedin_url="https://www.linkedin.com/in/meera-iyer-fixture",
            bucket="alumni",
            reasons=["From EIT Ranchi", "4 yrs at Northwind Labs", "Same role", "Senior"],
            rank=0,
        ),
        ReferrerCandidate(
            **common,
            provider_person_id=ROHAN,
            full_name="Rohan Das",
            job_title="Engineering Manager",
            title_levels=["manager"],
            role="software",
            linkedin_url="https://www.linkedin.com/in/rohan-das-fixture",
            bucket="tenure_same_role",
            reasons=["7 yrs at Northwind Labs", "Same role", "Manager"],
            rank=1,
        ),
        *(
            ReferrerCandidate(
                **common,
                provider_person_id=f"person-engineer-{n}",
                full_name=f"Engineer Number{n}",
                job_title="Software Engineer",
                role="software",
                linkedin_url=f"https://www.linkedin.com/in/engineer-{n}-fixture",
                bucket="same_role",
                reasons=["Same role"],
                rank=1 + n,
            )
            for n in range(1, 4)
        ),
    ]
    ReferrerCandidate.objects.bulk_create(people)
    return (
        ReferrerCandidate.objects.get(user=user, provider_person_id=MEERA),
        ReferrerCandidate.objects.get(user=user, provider_person_id=ROHAN),
    )


# --- Status buttons and Left ---


def test_request_sent_then_accepted_then_the_referral_request(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    meera, _ = found(user, job)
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


def test_someone_who_left_moves_down_and_can_be_put_back(signed_in: Client, user: User) -> None:
    job = job_for(user)
    _, rohan = found(user, job)
    url = f"/jobs/{job.id}/referrers/{rohan.id}/status"
    page = signed_in.post(url, {"status": "left"}).content.decode()
    assert '<span class="font-medium">Rohan Das</span> left the company.' in page
    assert "Replace" not in page  # the next person moves up for free instead
    page = signed_in.post(url, {"status": "shown"}).content.decode()
    assert "left the company." not in page
    rohan.refresh_from_db()
    assert rohan.status == "shown"


@pytest.mark.parametrize("status", ["shown", "request_sent", "accepted"])
def test_undoing_left_keeps_what_they_were(signed_in: Client, user: User, status: str) -> None:
    job = job_for(user)
    meera, _ = found(user, job)
    asked = timezone.now() - timedelta(days=3)
    ReferrerCandidate.objects.filter(pk=meera.pk).update(status=status, status_changed_at=asked)
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"
    for _ in range(2):  # a double click changes nothing more
        signed_in.post(url, {"status": "left"})
    meera.refresh_from_db()
    assert meera.status == "left"
    for _ in range(2):
        page = signed_in.post(url, {"status": "put_back"}).content.decode()
        assert "left the company." not in page and "a status we know" not in page
        meera.refresh_from_db()
        assert meera.status == status
        assert meera.status_changed_at == asked  # when they were asked is still that day


def test_undo_goes_back_a_step_in_the_tracker_too(signed_in: Client, user: User) -> None:
    job = job_for(user)
    meera, _ = found(user, job)
    application, _ = tracker.apply(user, job, channels=["cold_apply"])
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"

    def press(status: str) -> list[str]:
        assert signed_in.post(url, {"status": status}).status_code == 200
        application.refresh_from_db()
        types = ["referral_requested", "request_accepted"]
        events = application.events.filter(type__in=types).order_by("created_at")
        return list(events.values_list("type", flat=True))

    assert press("request_sent") == ["referral_requested"]
    assert press("accepted") == ["referral_requested", "request_accepted"]
    assert press("request_sent") == ["referral_requested"]  # Undo: not a second request
    assert "referral" in application.channels
    # Leaving the company, and being put back, changes nothing that was done.
    assert press("left") == press("shown") == ["referral_requested"]
    press("request_sent")
    assert press("shown") == [] and application.channels == ["cold_apply"]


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
    job = job_for(user)
    meera, _ = found(user, job)
    card = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Writing a note for each person" in card  # the notes come in the next request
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
    kinds = OutreachDraft.objects.filter(user=user, candidate_id=meera.id).values_list(
        "kind", flat=True
    )
    assert sorted(kinds) == ["connection_note", "referral_request"]
    # Up to date now: the card doesn't ask again.
    assert "Writing a note" not in signed_in.get(f"/jobs/{job.id}/referrers").content.decode()


def test_new_templates_make_new_notes(signed_in: Client, user: User) -> None:
    job = job_for(user)
    found(user, job)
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


def test_an_email_already_sent_isnt_written_again(user: User) -> None:
    job = job_for(user)
    meera, _ = found(user, job)
    contact = EmailContact.objects.create(
        user=user, job=job, candidate=meera, email="meera.iyer@northwind.example",
        source=EmailContact.Source.LIKELY,
    )  # fmt: skip
    old = OutreachDraft(user=user, job=job, kind="cold_email", meta={"basis": "old"})

    def kinds() -> list[str]:
        found_ = notes.todo([meera], {}, "new", {meera.id: contact}, {contact.id: old})
        return [k for t in found_ for k in t.kinds]

    assert "cold_email" in kinds()
    contact.sent_at = timezone.now()
    assert "cold_email" not in kinds()  # its follow-up quotes what was sent


def test_a_failed_note_offers_no_loop(signed_in: Client, user: User) -> None:
    job = job_for(user)
    found(user, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").respond(503)
        page = signed_in.post(f"/jobs/{job.id}/referrers/notes").content.decode()
    assert NOTES_FAILED.replace("'", "&#x27;") in page and 'hx-trigger="load"' not in page
    assert not OutreachDraft.objects.filter(user=user, candidate_id__isnull=False).exists()


# --- With no people search; who sees what ---


def test_with_no_people_search_the_card_shows_labelled_samples(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert "Sample people. Add your free Exa key to see real people at Northwind Labs" in page
    assert "Example Corp" in page and "Add your free Exa key (2 minutes)" in page
    assert f"/keys/exa?next=%2Fjobs%2F{job.id}%23referrers" in page
    assert "PDL" not in page and "People Data Labs" not in page
    response = signed_in.post(f"/jobs/{job.id}/referrers/find").content.decode()
    assert "Add your free Exa key to find people at this company." in response


def test_people_already_found_stay_on_the_card_without_a_search(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    found(user, job)
    page = signed_in.get(f"/jobs/{job.id}/referrers").content.decode()
    assert "Meera Iyer" in page and "Sample people" not in page
    assert "Add your free Exa key to find more people at Northwind Labs" in page
    assert "Find more people" not in page


def test_an_own_exa_key_turns_the_search_on(user: User) -> None:
    assert services.source(user) == ""
    keys.save(user, "exa", "exa-test-key-not-real", now=timezone.now())
    assert services.source(user) == "exa"


def test_nobody_sees_or_changes_another_users_referrers(
    client: Client, user: User, other: User
) -> None:
    client.force_login(user)
    job = job_for(user)
    meera, _ = found(user, job)
    client.force_login(other)
    # Not their job at all.
    assert client.get(f"/jobs/{job.id}/referrers").status_code == 404
    assert client.post(f"/jobs/{job.id}/referrers/find").status_code == 404
    # Even with the same job in their inbox, my people aren't theirs.
    UserJob.objects.create(user=other, job=job, origin=UserJob.Origin.PASTE)
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"
    assert client.post(url, {"status": "left"}).status_code == 404
    page = client.get(f"/jobs/{job.id}/referrers").content.decode()
    # They have no people search and no people, so they see the labelled samples (one of
    # which is also called Meera Iyer), never my real record.
    assert "Sample people." in page
    assert str(meera.id) not in page and "meera-iyer-fixture" not in page
    meera.refresh_from_db()
    assert meera.status == "shown"


def test_referrer_actions_need_sign_in_and_post(client: Client, user: User) -> None:
    job = job_for(user)
    assert client.get(f"/jobs/{job.id}/referrers").status_code == 302
    client.force_login(user)
    assert client.get(f"/jobs/{job.id}/referrers/find").status_code == 405
