# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Someone with a lot of jobs reaches all of them (common/paging.py): the lists used to
stop at the newest 100 jobs and 200 applications without a word. Needs Postgres (CI)."""

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs import views as jobs
from shortlist.jobs.models import Job, UserJob
from shortlist.runs.models import Run
from shortlist.tracker import todo
from shortlist.tracker import views as tracker
from shortlist.tracker.models import Application

from .test_jobs import make_run
from .test_tracker import job_for

pytestmark = pytest.mark.django_db
SIZE = 3


@pytest.fixture
def user(client: Client) -> User:
    user = User.objects.create_user("asha.many@example.com")
    client.force_login(user)
    return user


def seven(user: User) -> list[Job]:
    """Seven jobs, a day apart, the oldest first; each applied for the day it was added."""
    now = timezone.now()
    out = []
    for n in range(7):
        job, day = job_for(user, n, f"Company-{n}"), now - timedelta(days=7 - n)
        UserJob.objects.update_or_create(user=user, job=job, defaults={"origin": "paste"})
        UserJob.objects.filter(user=user, job=job).update(created_at=day)
        Application.objects.create(user=user, job=job, applied_at=day, channels=["cold_apply"])
        out.append(job)
    return out


@pytest.mark.parametrize("path", ["/jobs/", "/applications"])
def test_every_row_is_on_some_page(
    client: Client, user: User, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "JOBS_A_PAGE", SIZE)
    monkeypatch.setattr(tracker, "APPLICATIONS_A_PAGE", SIZE)
    seven(user)

    def shown(query: str) -> tuple[list[int], bool, bool]:
        html = client.get(path + query).content.decode()
        listed = html.split("</h1>", 1)[1]
        rows = [n for n in range(7) if f"Company-{n} · " in listed]
        return rows, "Newer " in listed, "Older " in listed

    assert shown("") == ([4, 5, 6], False, True)  # the newest, as before
    assert shown("?page=2") == ([1, 2, 3], True, True)
    assert shown("?page=3") == ([0], True, False)
    # Past the end (its last row was just deleted), or nonsense: the first page.
    for odd in ("4", "0", "-1", "x", "²", "9" * 30, ""):
        assert shown(f"?page={odd}") == ([4, 5, 6], False, True), odd


def test_a_short_list_has_no_page_links(client: Client, user: User) -> None:
    seven(user)
    for path in ("/jobs/", "/applications"):
        html = client.get(path).content.decode()
        assert "?page=" not in html, path


def test_a_review_still_waits_after_many_later_runs(user: User) -> None:
    """ "Waiting on you" looked at the newest 50 runs, whatever their state."""
    waiting, *others = seven(user)
    make_run(user, waiting, Run.Status.AWAITING_INPUT)
    for n in range(todo.LOOKED_AT + 5):
        make_run(user, others[n % len(others)], Run.Status.COMPLETED)
    kinds = [t.title for t in todo.waiting(user, timezone.now()) if t.kind == "review"]
    assert kinds == ["Review your resume for Company-0"]
