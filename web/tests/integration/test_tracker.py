# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The tracker (spec 3.11, flow 7): "I applied" with the channels already used ticked,
the day 5/7/14/21 plan walked on a controlled clock, the one-tap check, statuses,
follow-ups marked sent, notifications, stats, and who can see what. The AI service is
mocked with respx. Needs Postgres (CI)."""

import html
import json
import re
from datetime import datetime, timedelta
from importlib import import_module
from io import StringIO
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import respx
from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks
from shortlist.emails.models import EmailContact
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.tracker import followups, notify, plan, services, stats, todo
from shortlist.tracker.models import Application, ApplicationEvent, Notification

from .test_jobs import AI, JOB_TEXT, PARSED, add, make_run
from .test_outreach import _approved

pytestmark = pytest.mark.django_db

DRAFT = f"{AI}/v1/followups/draft"
IST = plan.IST


def ist(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def job_for(user: User, n: int = 0, company: str = "Northwind Labs") -> Job:
    """A parsed job; each `n` is a different posting."""
    suffix = f" Opening number {n}." if n else ""
    job = add(user, text=JOB_TEXT + suffix).job
    Job.objects.filter(pk=job.pk).update(parsed={**PARSED, "company": company}, company=company)
    job.refresh_from_db()
    return job


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.tracker@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.tracker@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def person(
    user: User, job: Job, name: str, status: str, *, rank: int = 0, when: datetime | None = None
) -> ReferrerCandidate:
    search, _ = ReferrerSearch.objects.get_or_create(
        user=user, job=job, defaults={"company_domain": "northwind.example"}
    )
    return ReferrerCandidate.objects.create(
        search=search,
        user=user,
        job=job,
        provider_person_id=uuid4().hex,
        full_name=name,
        bucket=ReferrerCandidate.Bucket.SAME_ROLE,
        rank=rank,
        status=status,
        status_changed_at=when,
        linkedin_url=f"https://www.linkedin.com/in/{name.split()[0].lower()}-fixture",
    )


def contact(
    user: User, job: Job, name: str, email: str, *, sent_at: datetime | None = None
) -> EmailContact:
    return EmailContact.objects.create(
        user=user,
        job=job,
        email=email,
        full_name=name,
        position="Talent Acquisition",
        source=EmailContact.Source.INBOX,
        sent_at=sent_at,
    )


def drafted(request: httpx.Request) -> httpx.Response:
    """The AI service: a short follow-up for each person, greeting them by first name."""
    body = json.loads(request.content)
    drafts = [
        {
            "id": p["id"],
            "body": f"Hi {p['first_name'] or 'there'}, following up (round {body['round']}).",
            "word_count": 6,
        }
        for p in body["people"]
    ]
    return httpx.Response(200, json={"drafts": drafts, "source": "template", "model": None})


def run_at(moment: datetime, reply: Any = drafted) -> tuple[followups.Pass, respx.Route]:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(DRAFT).mock(side_effect=reply)
        result = followups.run_due(moment)
    return result, route


def texts(user: User) -> list[str]:
    rows = Notification.objects.filter(user=user).order_by("created_at")
    return list(rows.values_list("text", flat=True))


# --- "I applied" ---


def test_the_card_ticks_the_channels_already_used(signed_in: Client, user: User) -> None:
    job = job_for(user)
    person(user, job, "Meera Iyer", "request_sent", when=timezone.now())
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=timezone.now())
    page = signed_in.get(f"/jobs/{job.id}/track").content.decode()
    for value in ("cold_apply", "referral", "email"):
        assert f'value="{value}" checked' in page
    assert "I applied" in page and "on day 5 it asks" in page
    detail = signed_in.get(f"/jobs/{job.id}").content.decode()
    assert 'id="tracker"' in detail and "Track it" in detail


def test_only_the_site_is_ticked_when_nothing_else_was_used(signed_in: Client, user: User) -> None:
    job = job_for(user)
    page = signed_in.get(f"/jobs/{job.id}/track").content.decode()
    assert 'value="cold_apply" checked' in page
    assert 'value="referral" checked' not in page and 'value="email" checked' not in page


def test_i_applied_tracks_it_once_with_its_history(signed_in: Client, user: User) -> None:
    job = job_for(user)
    asked = timezone.now() - timedelta(days=2)
    emailed = timezone.now() - timedelta(days=1)
    meera = person(user, job, "Meera Iyer", "accepted", when=asked)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=emailed)
    page = signed_in.post(
        f"/jobs/{job.id}/applied", {"channels": ["cold_apply", "referral", "email", "fax"]}
    ).content.decode()
    application = Application.objects.get(user=user, job=job)
    assert application.channels == ["cold_apply", "referral", "email"]  # "fax" dropped
    assert application.status == "applied" and application.next_action == "check"
    assert application.next_action_at == plan.due(application.applied_at, 5)
    assert "Tracked." in page and "we&#x27;ll ask whether Northwind Labs replied" in page
    events = [(e.type, e.created_at) for e in services.timeline(application)]
    assert events == [
        ("referral_requested", asked),
        ("request_accepted", asked),
        ("email_sent", emailed),
        ("applied", application.applied_at),
    ]
    found = {e.type: e.data for e in application.events.all()}
    assert found["referral_requested"] == {"candidate_id": str(meera.id)}
    assert found["email_sent"] == {"contact_id": str(priya.id)}  # ids only, never an address
    assert UserJob.objects.get(user=user, job=job).status == UserJob.Status.APPLIED
    # A double click doesn't make a second application or a second history.
    again = signed_in.post(f"/jobs/{job.id}/applied", {"channels": ["cold_apply"]})
    assert again.status_code == 200 and "Tracked." not in again.content.decode()
    assert Application.objects.filter(user=user).count() == 1
    assert application.events.count() == 4


def test_sent_hooks_after_applying_add_the_channel(signed_in: Client, user: User) -> None:
    job = job_for(user)
    services.apply(user, job, ["cold_apply"])
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example")
    response = signed_in.post(f"/jobs/{job.id}/emails/{priya.id}/sent", {"sent": "1"})
    assert "It&#x27;s in your tracker" in response.content.decode()
    application = Application.objects.get(user=user, job=job)
    assert application.channels == ["cold_apply", "email"]
    assert application.events.filter(type="email_sent", data__contact_id=str(priya.id)).exists()
    priya.refresh_from_db()
    assert priya.sent_at is not None
    # Undo clears the mark (the history keeps what happened).
    signed_in.post(f"/jobs/{job.id}/emails/{priya.id}/sent", {"sent": "0"})
    priya.refresh_from_db()
    assert priya.sent_at is None


def test_an_email_marked_sent_before_applying_is_picked_up_later(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example")
    page = signed_in.post(f"/jobs/{job.id}/emails/{priya.id}/sent", {"sent": "1"}).content.decode()
    assert "When you press “I applied”, it goes into your tracker." in page
    assert not Application.objects.filter(user=user).exists()
    page = signed_in.get(f"/jobs/{job.id}/track").content.decode()
    assert 'value="email" checked' in page


def test_i_applied_in_the_same_visit_knows_what_was_marked(signed_in: Client, user: User) -> None:
    """The ticks beside "I applied" were only drawn with the page, so pressed right after
    "I sent it" it saved "Applied on their site" alone, and nobody got a follow-up."""
    from .test_emails import people

    job, meera, _ = people(signed_in, user)
    email = contact(user, job, "Priya Shah", "priya.shah@northwind.example")

    def ticked(url: str, data: dict[str, str]) -> set[str]:
        page = signed_in.post(url, data).content.decode()
        card = page.split('<div id="tracker" hx-swap-oob="innerHTML">')[1]
        return set(re.findall(r'name="channels" value="(\w+)" checked', card))

    sent = f"/jobs/{job.id}/emails/{email.id}/sent"
    asked = f"/jobs/{job.id}/referrers/{meera.id}/status"
    assert ticked(sent, {"sent": "1"}) == {"cold_apply", "email"}
    assert ticked(asked, {"status": "request_sent"}) == {"cold_apply", "email", "referral"}
    assert ticked(sent, {"sent": "0", "card": "referrers"}) == {"cold_apply", "referral"}
    assert ticked(asked, {"status": "shown"}) == {"cold_apply"}


def test_a_waiting_application_gets_its_lost_channels_back(user: User) -> None:
    job = job_for(user)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example")
    EmailContact.objects.filter(pk=priya.pk).update(sent_at=timezone.now())
    application, _ = services.apply(user, job, ["cold_apply"])  # what the page sent
    assert followups.targets(application) == []
    import_module("shortlist.tracker.migrations.0003_missing_channels").restore(apps, None)
    application.refresh_from_db()
    assert application.channels == ["cold_apply", "email"]
    assert [t.contact for t in followups.targets(application)] == [priya]
    event, data = ApplicationEvent.Type.EMAIL_SENT, {"contact_id": str(priya.id)}
    services.unrecord(user, job, events=[event], data=data)  # "Undo"
    application.refresh_from_db()
    assert application.channels == ["cold_apply"]


def test_the_jobs_own_email_marked_sent(signed_in: Client, user: User) -> None:
    user_job, run, _ = _approved(user)
    job = user_job.job
    draft = OutreachDraft.objects.create(
        user=user,
        job=job,
        run=run,
        kind=OutreachDraft.Kind.COLD_EMAIL,
        subject="Backend Engineer application — Asha Verma",
        body="Hi there,\n\nI've applied for the Backend Engineer role.",
    )
    services.apply(user, job, ["cold_apply"])
    assert signed_in.post(f"/jobs/{job.id}/email-sent").status_code == 200
    draft.refresh_from_db()
    assert isinstance(draft.meta.get("sent_at"), str)
    application = Application.objects.get(user=user, job=job)
    assert "email" in application.channels
    assert application.events.filter(type="email_sent", data__draft_id=str(draft.id)).count() == 1
    page = signed_in.post(f"/jobs/{job.id}/email-sent").content.decode()  # twice: one event
    assert "Marked sent" in page and "I sent it" not in page
    assert application.events.filter(type="email_sent").count() == 1


def test_a_request_marked_sent_after_applying_adds_referral(signed_in: Client, user: User) -> None:
    from .test_emails import people

    job, meera, _ = people(signed_in, user)
    services.apply(user, job, ["cold_apply"])
    url = f"/jobs/{job.id}/referrers/{meera.id}/status"
    assert signed_in.post(url, {"status": "request_sent"}).status_code == 200
    signed_in.post(url, {"status": "accepted"})
    application = Application.objects.get(user=user, job=job)
    assert application.channels == ["cold_apply", "referral"]
    assert list(
        application.events.exclude(type="applied")
        .values_list("type", flat=True)
        .order_by("created_at")
    ) == ["referral_requested", "request_accepted"]


# --- The plan, on a controlled clock ---


def test_day_5_7_14_21(user: User) -> None:
    job = job_for(user)
    applied = ist(2026, 12, 1, 18, 30)
    meera = person(user, job, "Meera Iyer", "request_sent", rank=1, when=applied)
    rohan = person(user, job, "Rohan Mehta", "accepted", rank=2, when=applied)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=applied)
    application, _ = services.apply(user, job, ["cold_apply", "referral", "email"], now=applied)

    # Day 4: nothing is due yet.
    result, route = run_at(ist(2026, 12, 5, 10, 15))
    assert (result.done, route.called) == (0, False)
    assert texts(user) == []

    # Day 5, 10:15 IST: "Any reply?" (through the management command, as in the runbook).
    out = StringIO()
    call_command("run_followups", "--now", "2026-12-06T10:15+05:30", stdout=out)
    assert "Done 1" in out.getvalue()
    application.refresh_from_db()
    assert texts(user) == [
        "Any reply from Northwind Labs about the Backend Engineer role? One tap tells us."
    ]
    assert Notification.objects.get(user=user).url == f"/applications/{application.id}/check"
    assert (application.next_action, application.next_action_at) == (
        "followup1",
        ist(2026, 12, 8),
    )

    # The same day again: nothing new (one step per pass, nothing twice).
    result, _ = run_at(ist(2026, 12, 6, 18, 0))
    assert result.done == 0 and len(texts(user)) == 1

    # Day 7: the first follow-ups, one per person reached.
    result, route = run_at(ist(2026, 12, 8, 10, 15))
    assert result.done == 1
    sent = json.loads(route.calls.last.request.content)
    assert sent["round"] == 1 and sent["job_id"] == str(job.id)
    assert sent["people"] == [
        {"id": str(priya.id), "first_name": "Priya"},
        {"id": str(rohan.id), "first_name": "Rohan"},
    ]  # first names only: never an address, a surname or a profile link
    assert "priya.shah@" not in route.calls.last.request.content.decode()
    application.refresh_from_db()
    boxes = followups.drafts_for(application)
    assert [(d.kind, d.body) for d in boxes] == [
        ("followup_email", "Hi Priya, following up (round 1)."),
        ("followup_linkedin", "Hi Rohan, following up (round 1)."),
    ]
    email = boxes[0]
    assert email.subject == "Following up: Backend Engineer application"
    assert email.meta["contact_id"] == str(priya.id) and email.meta["round"] == 1
    assert boxes[1].candidate_id == rohan.id
    assert texts(user)[-1] == "Your follow-up for Northwind Labs is ready to send."
    assert application.next_action == "followup2"

    # Day 14: the last follow-ups replace the first ones.
    result, route = run_at(ist(2026, 12, 15, 10, 15))
    assert json.loads(route.calls.last.request.content)["round"] == 2
    application.refresh_from_db()
    assert [d.body for d in followups.drafts_for(application)] == [
        "Hi Priya, following up (round 2).",
        "Hi Rohan, following up (round 2).",
    ]
    assert texts(user)[-1] == "Your last follow-up for Northwind Labs is ready to send."
    assert application.next_action == "close"

    # Day 21: "No response", and a reminder to withdraw the request still pending.
    result, route = run_at(ist(2026, 12, 22, 10, 15))
    assert result.done == 1 and not route.called
    application.refresh_from_db()
    assert application.status == "no_response"
    assert (application.next_action, application.next_action_at) == ("", None)
    assert texts(user)[-1] == (
        "No reply from Northwind Labs in 21 days, so it's marked “No response”. You can "
        "reopen it anytime. 1 LinkedIn connection request for it is still pending: you "
        "might withdraw it."
    )
    reminder = application.events.get(type="withdraw_reminder")
    assert reminder.data == {"candidate_ids": [str(meera.id)]}

    # Nothing more after the close.
    result, _ = run_at(ist(2027, 1, 30, 10, 15))
    assert result.done == 0


def test_the_users_own_days(user: User) -> None:
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(
        followup_days={"check": 2, "followup1": 4, "followup2": 9, "close": 12}
    )
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"], now=ist(2026, 12, 1, 9))
    assert application.next_action_at == ist(2026, 12, 3)
    run_at(ist(2026, 12, 3, 10, 15))
    application.refresh_from_db()
    assert (application.next_action, application.next_action_at) == ("followup1", ist(2026, 12, 5))


def test_applied_on_the_site_only_needs_no_follow_up_text(user: User) -> None:
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    result, route = run_at(ist(2026, 12, 8, 10, 15))
    assert result.done == 1 and not route.called
    application.refresh_from_db()
    assert application.next_action == "followup2" and not followups.drafts_for(application)


def test_a_channel_without_a_person_greets_there(user: User) -> None:
    """Ticked "Emailed someone" without marking anyone here: one follow-up to fill in."""
    job = job_for(user)
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    _, route = run_at(ist(2026, 12, 8, 10, 15))
    assert json.loads(route.calls.last.request.content)["people"][0]["first_name"] == ""
    [draft] = followups.drafts_for(application)
    assert draft.body.startswith("Hi there,") and draft.meta["contact_id"] is None


def test_a_follow_up_that_cant_be_written_stays_due(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    result, route = run_at(ist(2026, 12, 8, 10, 15), reply=httpx.Response(503))
    assert (result.done, result.failed) == (0, 1) and route.called
    application.refresh_from_db()
    assert application.next_action == "followup1"
    assert not followups.drafts_for(application) and texts(user) == []
    # Next morning it works.
    result, _ = run_at(ist(2026, 12, 9, 10, 15))
    application.refresh_from_db()
    assert result.done == 1 and application.next_action == "followup2"
    assert len(followups.drafts_for(application)) == 1


def test_follow_ups_are_written_with_no_transaction_open(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    baseline, depths = len(connection.savepoint_ids), []

    def writing(request: httpx.Request) -> httpx.Response:
        depths.append(len(connection.savepoint_ids))
        return drafted(request)

    result, _ = run_at(ist(2026, 12, 8, 10, 15), reply=writing)
    assert result.done == 1 and depths == [baseline]  # no row locked while it writes
    application.refresh_from_db()
    assert application.next_action == "followup2" and len(followups.drafts_for(application)) == 1


def test_a_change_made_while_follow_ups_are_written_wins(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )

    def meanwhile(request: httpx.Request) -> httpx.Response:
        services.set_status(application, "interview", now=ist(2026, 12, 8, 10, 15))
        return drafted(request)

    result, _ = run_at(ist(2026, 12, 8, 10, 15), reply=meanwhile)
    assert result.done == 1
    application.refresh_from_db()
    assert application.status == "interview"
    assert not followups.drafts_for(application) and texts(user) == []  # nothing for it now


def test_an_application_another_pass_is_on_is_left_to_it(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    with locks.held("followups", application.pk):
        result, route = run_at(ist(2026, 12, 8, 10, 15))
    assert result.done == 1 and not route.called
    application.refresh_from_db()
    assert application.next_action == "followup1"  # the other pass takes it


def test_a_missing_draft_for_someone_counts_as_not_written(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    empty = httpx.Response(200, json={"drafts": [], "source": "template", "model": None})
    result, _ = run_at(ist(2026, 12, 8, 10, 15), reply=empty)
    assert result.failed == 1
    application.refresh_from_db()
    assert application.next_action == "followup1"


def test_decided_applications_get_no_steps(user: User) -> None:
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"], now=ist(2026, 12, 1, 9))
    services.set_status(application, "interview", now=ist(2026, 12, 3))
    result, _ = run_at(ist(2026, 12, 30, 10, 15))
    assert result.done == 0 and texts(user) == []


def test_the_daily_task_catches_up_one_step_per_application(user: User) -> None:
    from shortlist.tracker.tasks import daily_followups

    jobs = [job_for(user, n) for n in range(3)]
    for job in jobs:
        services.apply(user, job, ["cold_apply"], now=ist(2026, 12, 1, 9))
    with respx.mock(assert_all_called=False):
        result = daily_followups.call(now="2026-12-30T10:15:00+05:30")
    assert result == {"done": 3, "failed": 0, "more": False}
    assert set(Application.objects.values_list("next_action", flat=True)) == {"followup1"}


# --- The one-tap check, statuses and follow-ups sent ---


def test_the_one_tap_check(signed_in: Client, user: User) -> None:
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"])
    url = f"/applications/{application.id}/check"
    page = signed_in.get(url).content.decode()
    assert "Any reply from Northwind Labs?" in page and "Yes, they replied" in page
    page = signed_in.post(url, {"answer": "no_reply"}).content.decode()
    assert "no reply yet" in page
    application.refresh_from_db()
    assert application.next_action == "followup1" and application.is_open
    page = signed_in.post(url, {"answer": "replied"}).content.decode()
    assert "Marked “Replied”" in page
    application.refresh_from_db()
    assert application.status == "replied" and application.callback_at is not None
    assert application.next_action == ""
    answers = application.events.filter(type="check_answered").values_list("data", flat=True)
    assert [a["answer"] for a in answers.order_by("created_at")] == ["no_reply", "replied"]
    # Nonsense is ignored.
    signed_in.post(url, {"answer": "maybe"})
    assert application.events.filter(type="check_answered").count() == 2


def test_rejected_from_the_check(signed_in: Client, user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    signed_in.post(f"/applications/{application.id}/check", {"answer": "rejected"})
    application.refresh_from_db()
    assert application.status == "rejected" and application.callback_at is None
    assert application.events.filter(type="rejected").exists()


def test_statuses_and_reopening(signed_in: Client, user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    url = f"/applications/{application.id}/status"
    signed_in.post(url, {"status": "interview"})
    application.refresh_from_db()
    first_callback = application.callback_at
    assert application.status == "interview" and first_callback is not None
    assert application.next_action == "" and application.next_action_at is None
    signed_in.post(url, {"status": "offer"})
    application.refresh_from_db()
    assert application.callback_at == first_callback  # the first reply counts
    signed_in.post(url, {"status": "applied"})  # reopened: the plan is where it was
    application.refresh_from_db()
    assert application.is_open and application.next_action == "check"
    bad = signed_in.post(url, {"status": "no_response"}, follow=True).content.decode()
    assert "That isn&#x27;t a status we know." in bad
    types = list(application.events.values_list("type", flat=True).order_by("created_at"))
    assert types == ["applied", "interview", "offer"]


def test_channels_and_notes(signed_in: Client, user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    signed_in.post(
        f"/applications/{application.id}/update",
        {"channels": ["email", "cold_apply"], "notes": "  Spoke to Priya at the meetup.  "},
    )
    application.refresh_from_db()
    assert application.channels == ["cold_apply", "email"]
    assert application.notes == "Spoke to Priya at the meetup."


def test_the_application_page_and_marking_a_follow_up_sent(signed_in: Client, user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=ist(2026, 12, 1))
    rohan = person(user, job, "Rohan Mehta", "accepted", when=ist(2026, 12, 1))
    application, _ = services.apply(user, job, ["email", "referral"], now=ist(2026, 12, 1, 9))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    run_at(ist(2026, 12, 8, 10, 15))
    page = signed_in.get(f"/applications/{application.id}").content.decode()
    assert 'id="followups"' in page
    assert "Email to Priya Shah" in page and "Open in Gmail" in page
    assert "LinkedIn message to Rohan Mehta" in page and rohan.linkedin_url in page
    links = [urlsplit(html.unescape(href)) for href in re.findall(r'href="([^"]+)"', page)]
    gmail = [link for link in links if link.hostname == "mail.google.com"]
    assert any("priya.shah%40northwind.example" in link.query for link in gmail)
    email = next(d for d in followups.drafts_for(application) if d.kind == "followup_email")
    url = f"/applications/{application.id}/followups/{email.id}/sent"
    assert signed_in.post(url).status_code == 302
    signed_in.post(url)
    email.refresh_from_db()
    assert isinstance(email.meta.get("sent_at"), str)
    sent = application.events.filter(type="followup_sent")
    assert sent.count() == 1 and sent.get().channel == "email"
    assert sent.get().data == {"draft_id": str(email.id), "round": 1}


# --- Lists, notifications, stats ---


def test_the_applications_list(signed_in: Client, user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    page = signed_in.get("/applications").content.decode()
    assert "Backend Engineer" in page and "Northwind Labs" in page
    assert f"/applications/{application.id}" in page and "Waiting to hear" in page


def test_notifications_and_the_bell(signed_in: Client, user: User, other: User) -> None:
    notify.send(user.id, "check", "Any reply from Northwind Labs?", "/applications")
    notify.send(user.id, "closed", "No reply from Contoso.", "/applications")
    notify.send(other.id, "check", "Someone else's.", "/applications")
    page = signed_in.get("/applications").content.decode()
    assert '<span class="badge">2</span>' in page
    listed = signed_in.get("/notifications").content.decode()
    assert "Any reply from Northwind Labs?" in listed and "Someone else" not in listed
    assert notify.unread_count(user) == 0 and notify.unread_count(other) == 1
    assert '<span class="badge">' not in signed_in.get("/applications").content.decode()


def test_stats_per_channel(signed_in: Client, user: User) -> None:
    now = timezone.now()
    setups = [
        (["cold_apply"], "no_response", None),
        (["cold_apply"], "applied", None),
        (["cold_apply", "referral"], "interview", 4),
        (["referral"], "replied", 2),
        (["email"], "rejected", None),
    ]
    for n, (channels, status, days) in enumerate(setups):
        job = job_for(user, n, company=f"Company {n}")
        application, _ = services.apply(user, job, channels, now=now - timedelta(days=10))
        Application.objects.filter(pk=application.pk).update(
            status=status,
            callback_at=(application.applied_at + timedelta(days=days)) if days else None,
        )
    result = stats.compute(user)
    by = {r.key: (r.applications, r.callbacks) for r in result.rows}
    assert by == {"cold_apply": (3, 1), "referral": (2, 2), "email": (1, 0)}
    assert (result.total.applications, result.total.callbacks, result.total.percent) == (5, 2, 40)
    assert (result.median_days_to_reply, result.replies) == (3.0, 2)
    page = signed_in.get("/stats").content.decode()
    assert "40%" in page and "100%" in page and "Small sample<span" in page


def test_stats_with_nothing_yet(signed_in: Client) -> None:
    assert signed_in.get("/stats").status_code == 200


# --- Who can see what ---


def test_nobody_sees_or_changes_another_users_applications(
    client: Client, user: User, other: User
) -> None:
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"])
    draft = OutreachDraft.objects.create(
        user=user,
        job=job,
        kind=OutreachDraft.Kind.FOLLOWUP_EMAIL,
        body="Hi there",
        meta={"application_id": str(application.id)},
    )
    client.force_login(other)
    base = f"/applications/{application.id}"
    assert client.get(base).status_code == 404
    assert client.get(f"{base}/check").status_code == 404
    assert client.post(f"{base}/check", {"answer": "rejected"}).status_code == 404
    assert client.post(f"{base}/status", {"status": "withdrawn"}).status_code == 404
    assert client.post(f"{base}/update", {"notes": "x"}).status_code == 404
    assert client.post(f"{base}/followups/{draft.id}/sent").status_code == 404
    assert client.post(f"/jobs/{job.id}/applied", {"channels": ["email"]}).status_code == 404
    assert client.get(f"/jobs/{job.id}/track").status_code == 404
    application.refresh_from_db()
    assert application.status == "applied" and application.notes == ""
    assert Application.objects.filter(user=other).count() == 0
    assert other.id not in set(Application.objects.values_list("user_id", flat=True))


def test_tracker_pages_need_sign_in_and_post(client: Client, user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    for path in ("/applications", f"/applications/{application.id}", "/notifications", "/stats"):
        response = client.get(path)
        assert response.status_code == 302 and "login" in response["Location"]
    client.force_login(user)
    assert client.get(f"/applications/{application.id}/status").status_code == 405
    assert client.get(f"/jobs/{application.job_id}/applied").status_code == 405


def test_events_keep_ids_not_contact_details(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=timezone.now())
    person(user, job, "Meera Iyer", "accepted", when=timezone.now())
    application, _ = services.apply(user, job, ["email", "referral"])
    stored = json.dumps(list(application.events.values_list("data", flat=True)))
    assert "priya" not in stored.lower() and "meera" not in stored.lower()
    assert ApplicationEvent.objects.filter(application=application).count() == 4


# --- Follow-ups only to someone who can get them ---


def test_no_follow_up_after_every_email_bounced(user: User) -> None:
    job = job_for(user)
    bounced = contact(user, job, "Priya Shah", "priya@northwind.example", sent_at=timezone.now())
    EmailContact.objects.filter(pk=bounced.pk).update(outcome=EmailContact.Outcome.BOUNCED)
    application, _ = services.apply(user, job, ["email"])
    assert followups.targets(application) == []


def test_no_follow_up_while_no_request_is_accepted(user: User) -> None:
    job = job_for(user)
    asked = person(user, job, "Meera Iyer", "request_sent", when=timezone.now())
    application, _ = services.apply(user, job, ["referral"])
    assert followups.targets(application) == []
    ReferrerCandidate.objects.filter(pk=asked.pk).update(status="accepted")
    assert [t.first_name for t in followups.targets(application)] == ["Meera"]


def test_a_channel_ticked_with_nobody_marked_still_gets_one(user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["email", "referral"])
    assert [(t.channel, t.first_name) for t in followups.targets(application)] == [
        ("email", ""),
        ("linkedin", ""),
    ]


def test_an_email_sent_before_another_run_is_remembered(user: User) -> None:
    user_job, run = _approved(user)[:2]
    job = user_job.job
    sent = OutreachDraft.objects.create(
        user=user,
        job=job,
        run=run,
        kind=OutreachDraft.Kind.COLD_EMAIL,
        subject="Backend Engineer application",
        body="Hi there",
        meta={"sent_at": timezone.now().isoformat()},
    )
    OutreachDraft.objects.create(
        user=user,
        job=job,
        run=make_run(user, job),
        kind=OutreachDraft.Kind.COLD_EMAIL,
        subject="Another draft",
        body="Hi there",
        meta={},
    )
    assert "email" in services.suggested_channels(user, job)
    application, _ = services.apply(user, job, ["cold_apply", "email"])
    event = application.events.get(type=ApplicationEvent.Type.EMAIL_SENT)
    assert event.data == {"draft_id": str(sent.id)}
    (target,) = followups.targets(application)
    assert followups._subject(application, target) == "Re: Backend Engineer application"
    # A bounce elsewhere doesn't end it: this one went to someone the user found.
    gone = contact(user, job, "Priya Shah", "priya@northwind.example", sent_at=timezone.now())
    EmailContact.objects.filter(pk=gone.pk).update(outcome=EmailContact.Outcome.BOUNCED)
    assert [t.first_name for t in followups.targets(application)] == [""]


def test_a_wrong_tap_costs_neither_the_follow_ups_nor_the_stats(user: User) -> None:
    # The day-5 check is one tap. "They replied" by mistake, then Reopen, used to end the
    # follow-ups for good and count a callback nobody made.
    application, _ = services.apply(user, job_for(user), ["email"], now=ist(2026, 12, 1, 12))
    services.answer_check(application, services.REPLIED, ist(2026, 12, 6, 11))
    assert stats.compute(user).total.callbacks == 1
    services.set_status(application, Application.Status.APPLIED, ist(2026, 12, 6, 11, 5))
    application.refresh_from_db()
    assert application.next_action == "followup1"  # the check has had its answer
    assert application.next_action_at == ist(2026, 12, 8, 0)
    assert stats.compute(user).total.callbacks == 0


def test_a_reply_taken_back_days_later_still_counts(user: User) -> None:
    application, _ = services.apply(user, job_for(user), ["email"], now=ist(2026, 12, 1, 12))
    services.set_status(application, Application.Status.REPLIED, ist(2026, 12, 3, 11))
    services.set_status(application, Application.Status.APPLIED, ist(2026, 12, 9, 11))
    application.refresh_from_db()
    assert (application.next_action, application.callback_at) == ("followup2", ist(2026, 12, 3, 11))
    # Rejected after a reply, then reopened: they did reply.
    services.set_status(application, Application.Status.REJECTED, ist(2026, 12, 9, 12))
    services.set_status(application, Application.Status.APPLIED, ist(2026, 12, 9, 12, 5))
    assert application.callback_at == ist(2026, 12, 3, 11)


def test_reopened_after_its_last_day_it_promises_no_follow_ups(
    signed_in: Client, user: User
) -> None:
    now = timezone.now()
    application, _ = services.apply(user, job_for(user), ["email"], now=now)
    page = reverse("application", args=[application.id])
    assert "follow-ups appear here" in signed_in.get(page).content.decode()
    Application.objects.filter(pk=application.pk).update(
        applied_at=now - timedelta(days=22),
        status="no_response",
        next_action="",
        next_action_at=None,
    )
    application.refresh_from_db()
    assert "Reopen it, and they pick up" in signed_in.get(page).content.decode()
    services.set_status(application, Application.Status.APPLIED)
    body = signed_in.get(page).content.decode()
    assert application.next_action == "" and "follow-ups appear here" not in body
    assert "the days for them have passed" in body


# --- An old "Any reply?" page, and people who can't be written to any more ---


@pytest.mark.parametrize(
    ("status", "answer", "after", "said"),
    [
        ("no_response", "replied", "replied", "Marked “Replied”"),  # after day 21 closed it
        ("withdrawn", "replied", "replied", "Marked “Replied”"),
        ("replied", "rejected", "rejected", "Marked “Rejected”"),
        ("no_response", "rejected", "rejected", "Marked “Rejected”"),
        ("interview", "replied", "interview", "It's marked “Interview”"),  # it says more
        ("rejected", "replied", "rejected", "It's marked “Rejected”"),
        ("no_response", "no_reply", "no_response", "It's marked “No response”"),
    ],
)
def test_an_answer_after_it_was_decided(
    signed_in: Client, user: User, status: str, answer: str, after: str, said: str
) -> None:
    application, _ = services.apply(user, job_for(user), ["cold_apply"])
    Application.objects.filter(pk=application.pk).update(
        status=status, next_action="", next_action_at=None
    )
    url = f"/applications/{application.id}/check"
    assert f"marked “{Application.Status(status).label}”" in signed_in.get(url).content.decode()
    page = html.unescape(signed_in.post(url, {"answer": answer}).content.decode())
    application.refresh_from_db()
    assert application.status == after and application.next_action == ""
    assert said in page  # the page says what was saved
    assert "We'll keep it open" not in page
    if after == "replied":
        assert application.callback_at is not None  # Stats counts it
        assert application.events.filter(type="reply").exists()


def test_a_follow_up_goes_away_when_it_cant_reach_them(signed_in: Client, user: User) -> None:
    job = job_for(user)
    applied = ist(2026, 12, 1, 12)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=applied)
    meera = person(user, job, "Meera Iyer", "accepted", when=applied)
    application, _ = services.apply(user, job, ["email", "referral"], now=applied)
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    run_at(ist(2026, 12, 8, 10))
    url = f"/applications/{application.id}"
    waiting = ist(2026, 12, 8, 12)

    def shown() -> tuple[bool, bool, list[str]]:
        page = signed_in.get(url).content.decode()
        kinds = [t.kind for t in todo.waiting(user, waiting)]
        return "Hi Priya" in page, "Hi Meera" in page, kinds

    assert shown() == (True, True, ["followup"])
    EmailContact.objects.filter(pk=priya.pk).update(outcome="bounced")
    assert shown() == (False, True, ["followup"])
    ReferrerCandidate.objects.filter(pk=meera.pk).update(status="left")
    assert shown() == (False, False, [])  # nothing is waiting: nobody can get one
    EmailContact.objects.filter(pk=priya.pk).update(outcome="")
    assert shown() == (True, False, ["followup"])  # it went through after all
    EmailContact.objects.filter(pk=priya.pk).update(sent_at=None)  # "I sent it", undone
    assert shown() == (False, False, [])
    ReferrerCandidate.objects.filter(pk=meera.pk).delete()  # the nightly clean-up, later
    assert shown() == (False, False, [])


def test_someone_emailed_who_left_gets_no_follow_up(user: User) -> None:
    job = job_for(user)
    applied = ist(2026, 12, 1, 12)
    ravi = person(user, job, "Ravi Kumar", "shown")  # emailed, never asked on LinkedIn
    sent = contact(user, job, "Ravi Kumar", "ravi.kumar@northwind.example", sent_at=applied)
    EmailContact.objects.filter(pk=sent.pk).update(candidate=ravi)
    application, _ = services.apply(user, job, ["email"], now=applied)
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    assert [t.first_name for t in followups.targets(application)] == ["Ravi"]
    run_at(ist(2026, 12, 8, 10))
    assert len(followups.drafts_for(application)) == 1
    ReferrerCandidate.objects.filter(pk=ravi.pk).update(status="left")
    assert followups.targets(application) == []  # none for the next round
    assert followups.drafts_for(application) == []  # nor the one already written


@pytest.mark.parametrize("before", ["request_sent", "accepted"])
def test_someone_asked_who_left_gets_no_follow_up(user: User, before: str) -> None:
    """It was written to "Hi there", for nobody the user could send it to."""
    job = job_for(user)
    ravi = person(user, job, "Ravi Kumar", before)
    application, _ = services.apply(user, job, ["referral"], now=ist(2026, 12, 1, 12))
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    ReferrerCandidate.objects.filter(pk=ravi.pk).update(status="left", before_left=before)
    assert followups.targets(application) == []
    _, route = run_at(ist(2026, 12, 8, 10))
    assert not route.called and followups.drafts_for(application) == []
    assert texts(user) == []


def test_checks_and_closes_dont_wait_behind_follow_ups(user: User) -> None:
    steps = {}
    for n, step in enumerate(["followup1", "check", "followup2", "close"]):
        application, _ = services.apply(
            user, job_for(user, n), ["cold_apply"], now=ist(2026, 11, 1, 12)
        )
        steps[application.pk] = step
        Application.objects.filter(pk=application.pk).update(
            next_action=step, next_action_at=ist(2026, 12, 1 + n)
        )
    due = followups.due(ist(2026, 12, 8), 10)
    assert [steps[pk] for pk in due] == ["check", "close", "followup1", "followup2"]


def test_one_applications_trouble_doesnt_stop_the_pass(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(2):
        application, _ = services.apply(
            user, job_for(user, n), ["cold_apply"], now=ist(2026, 12, 1, 12)
        )
        Application.objects.filter(pk=application.pk).update(
            next_action="check", next_action_at=ist(2026, 12, 5 + n)
        )
    real, broken = followups._check, [True]

    def check(application: Application) -> None:
        if broken:
            broken.pop()
            raise RuntimeError("no")
        real(application)

    monkeypatch.setattr(followups, "_check", check)
    result, _ = run_at(ist(2026, 12, 8))
    assert (result.done, result.failed) == (1, 1)
    assert len(texts(user)) == 1


def test_a_follow_up_already_sent_stays_on_the_page(signed_in: Client, user: User) -> None:
    job = job_for(user)
    applied = ist(2026, 12, 1, 12)
    priya = contact(user, job, "Priya Shah", "priya.shah@northwind.example", sent_at=applied)
    application, _ = services.apply(user, job, ["email"], now=applied)
    Application.objects.filter(pk=application.pk).update(
        next_action="followup1", next_action_at=ist(2026, 12, 8)
    )
    run_at(ist(2026, 12, 8, 10))
    draft = OutreachDraft.objects.get(user=user, kind="followup_email")
    signed_in.post(f"/applications/{application.id}/followups/{draft.id}/sent")
    EmailContact.objects.filter(pk=priya.pk).update(outcome="bounced")
    assert "Hi Priya" in signed_in.get(f"/applications/{application.id}").content.decode()
