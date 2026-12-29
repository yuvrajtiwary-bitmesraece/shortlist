# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The "Waiting on you" list (tracker/todo.py): what's waiting on the user, worked out on each
visit: a resume to review, an approved resume not yet sent, and tracked applications
whose next step is due. Oldest first, only the user's own, on the home page and the
Jobs inbox. Needs Postgres (CI)."""

from datetime import datetime, timedelta

import pytest
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import Run
from shortlist.tracker import followups, services, todo
from shortlist.tracker.models import Application

from .test_jobs import make_run
from .test_tracker import contact, ist, job_for, run_at

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.todo@example.com")


def approved(user: User, job: Job, when: datetime) -> ResumeVersion:
    return ResumeVersion.objects.create(
        user=user,
        job=job,
        run=make_run(user, job),
        status=ResumeVersion.Status.APPROVED,
        approved_at=when,
    )


def due(
    user: User, job: Job, action: str, applied: datetime, at: datetime, channel: str = "email"
) -> Application:
    application, _ = services.apply(user, job, [channel], now=applied)
    Application.objects.filter(pk=application.pk).update(next_action=action, next_action_at=at)
    return application


def test_no_follow_up_when_there_is_nobody_to_write_to(user: User) -> None:
    now = timezone.now()
    then = now - timedelta(days=8)
    due(user, job_for(user, 1, "Umbrella"), "followup1", then, now, channel="cold_apply")
    assert todo.for_user(user, now) == ([], 0)


def test_each_kind_oldest_first(user: User) -> None:
    now = timezone.now()
    review = job_for(user, 1, "Acme")
    Run.objects.filter(pk=make_run(user, review, Run.Status.AWAITING_INPUT).pk).update(
        created_at=now - timedelta(hours=3)
    )
    globex = job_for(user, 2, "Globex")
    approved(user, globex, now - timedelta(days=2))
    services.apply(user, job_for(user, 3, "Initech"), ["cold_apply"], now=now - timedelta(days=6))
    due(user, job_for(user, 4, "Umbrella"), "followup1", now - timedelta(days=8), now)
    due(user, job_for(user, 5, "Hooli"), "close", now - timedelta(days=22), now - timedelta(days=3))

    items, total = todo.for_user(user, now)

    assert total == 5
    assert [(t.kind, t.title) for t in items] == [
        ("close", "Close Hooli"),  # due 3 days ago
        ("apply", "Apply to Globex"),  # ready 2 days ago
        ("check", "Any reply from Initech?"),  # due from the start of day 5: yesterday
        ("review", "Review your resume for Acme"),  # 3 hours ago
        ("followup", "Follow up with Umbrella"),  # due just now
    ]
    ready = items[1]
    assert ready.detail.startswith("Backend Engineer · ready 2 days ago.")
    assert ready.url == f"/jobs/{globex.pk}"
    assert items[2].url.endswith("/check")
    assert "Day 8 since you applied" in items[4].detail
    assert "No reply in 22 days" in items[0].detail


def test_a_review_isnt_asked_for_after_applying(user: User) -> None:
    job = job_for(user, 1, "Acme")
    run = make_run(user, job, Run.Status.AWAITING_INPUT)
    now = timezone.now()
    services.apply(user, job, ["cold_apply"], now=now)
    assert todo.for_user(user, now) == ([], 0)
    # A new check started after applying is wanted.
    Run.objects.filter(pk=run.pk).update(created_at=now + timedelta(minutes=5))
    assert [t.kind for t in todo.for_user(user, now)[0]] == ["review"]


def test_what_is_done_or_not_due_drops_out(user: User) -> None:
    now = timezone.now()
    reviewed = job_for(user, 1, "Acme")
    make_run(user, reviewed, Run.Status.AWAITING_INPUT)
    make_run(user, reviewed, Run.Status.COMPLETED)  # a newer run: that review is over
    sent = job_for(user, 2, "Globex")
    approved(user, sent, now - timedelta(days=1))
    services.apply(user, sent, ["cold_apply"], now=now)  # applied today: nothing due yet
    closed = job_for(user, 3, "Initech")
    approved(user, closed, now - timedelta(days=1))
    Job.objects.filter(pk=closed.pk).update(closed_at=now)
    answered = due(user, job_for(user, 4, "Umbrella"), "check", now - timedelta(days=6), now)
    Application.objects.filter(pk=answered.pk).update(status=Application.Status.INTERVIEW)
    later = job_for(user, 5, "Hooli")
    due(user, later, "followup1", now, now + timedelta(days=7))

    assert todo.for_user(user, now) == ([], 0)


def kinds(user: User, now: datetime) -> list[tuple[str, str]]:
    return [(t.kind, t.key.split(":")[0]) for t in todo.waiting(user, now)]


def test_the_daily_pass_leaves_the_users_part_on_the_list(user: User) -> None:
    # The pass (10:15) moved each application on before the reminders (10:45) looked, so
    # they never mentioned a day-5 check or a follow-up ready to send.
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya@northwind.example", sent_at=ist(2026, 12, 1, 12))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 12))

    assert kinds(user, ist(2026, 12, 5, 10, 45)) == []
    run_at(ist(2026, 12, 6, 10, 15))
    assert kinds(user, ist(2026, 12, 6, 10, 45)) == [("check", "check")]
    assert kinds(user, ist(2026, 12, 7, 10, 45)) == [("check", "check")]  # same key: no new email
    run_at(ist(2026, 12, 8, 10, 15))
    assert kinds(user, ist(2026, 12, 8, 10, 45)) == [("followup", "followup1")]
    run_at(ist(2026, 12, 15, 10, 15))
    assert kinds(user, ist(2026, 12, 16, 10, 45)) == [("followup", "followup2")]

    (draft,) = followups.drafts_for(application)
    draft.meta["sent_at"] = ist(2026, 12, 16, 11).isoformat()
    draft.save()
    assert kinds(user, ist(2026, 12, 16, 12)) == []


def test_an_answered_check_and_a_closed_application_ask_for_nothing(user: User) -> None:
    job = job_for(user)
    contact(user, job, "Priya Shah", "priya@northwind.example", sent_at=ist(2026, 12, 1, 12))
    application, _ = services.apply(user, job, ["email"], now=ist(2026, 12, 1, 12))
    run_at(ist(2026, 12, 6, 10, 15))
    application.refresh_from_db()
    services.answer_check(application, services.NO_REPLY, ist(2026, 12, 6, 11))
    assert kinds(user, ist(2026, 12, 6, 12)) == []

    run_at(ist(2026, 12, 8, 10, 15))
    application.refresh_from_db()
    services.set_status(application, Application.Status.INTERVIEW)
    assert kinds(user, ist(2026, 12, 8, 12)) == []
    # Reopened: the follow-up written that morning is waiting again.
    services.set_status(application, Application.Status.APPLIED, ist(2026, 12, 8, 12))
    assert kinds(user, ist(2026, 12, 8, 12)) == [("followup", "followup1")]


def test_only_the_users_own(user: User) -> None:
    other = User.objects.create_user("bob.todo@example.com")
    approved(other, job_for(other, 1, "Acme"), timezone.now())
    assert todo.for_user(user, timezone.now()) == ([], 0)
    assert todo.for_user(other, timezone.now())[1] == 1


def test_at_most_six_shown_with_the_count(user: User) -> None:
    now = timezone.now()
    for n in range(1, 9):
        approved(user, job_for(user, n, f"Company {n}"), now - timedelta(hours=n))
    items, total = todo.for_user(user, now)
    assert total == 8 and len(items) == todo.MAX_SHOWN
    assert items[0].title == "Apply to Company 8"  # the oldest first


def test_the_home_page_and_the_inbox_show_it(client: Client, user: User) -> None:
    client.force_login(user)
    home = client.get("/").content.decode()
    assert "You're all caught up" in home
    assert "Waiting on you" not in home
    assert "Waiting on you" not in client.get("/jobs/").content.decode()

    approved(user, job_for(user, 1, "Globex"), timezone.now())
    home = client.get("/").content.decode()
    assert "Waiting on you" in home and "Apply to Globex" in home
    assert "You're all caught up" not in home
    inbox = client.get("/jobs/").content.decode()
    assert "Waiting on you" in inbox and 'data-kind="apply"' in inbox


def test_visitors_see_no_panel(client: Client) -> None:
    page = client.get("/").content.decode()
    assert "Waiting on you" not in page and "all caught up" not in page
