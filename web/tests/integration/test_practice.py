# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The AI Mock Interview link (spec 3.15) on the job and application pages: hidden without
a template, quiet until the application reaches "Interview", then a card of its own; the
gaps come from this user's newest fit report. Needs Postgres (CI)."""

import html
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.runs.models import FitReport, Run
from shortlist.tracker import services
from shortlist.tracker.models import Application

from .test_tracker import job_for

pytestmark = pytest.mark.django_db

TEMPLATE = (
    "https://mock.example/dashboard/new?type=technical"
    "&role={title}&company={company}&skills={skills}"
)
BUTTON = "Practice for this interview ↗"
# test_jobs.PARSED: r1 "4+ years of Python", r2 "Django and PostgreSQL in production", r3 Kafka.
R1 = ("r1", "must", "4+ years of Python")
R2 = ("r2", "must", "Django and PostgreSQL in production")
R3 = ("r3", "nice", "Kafka")


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.practice@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def fit(user: User, job: Job, statuses: dict[str, str], *, ago: int = 0) -> FitReport:
    run = Run.objects.create(
        user=user, job=job, billing=Run.Billing.OWNER, status="completed", thread_id="p"
    )
    Run.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(minutes=ago))
    rows = [
        {"id": rid, "kind": kind, "text": text, "status": statuses[rid], "evidence_ids": []}
        for rid, kind, text in (R1, R2, R3)
    ]
    return FitReport.objects.create(
        run=run, score=60, requirements=rows, knockouts=[], recommendation="stretch"
    )


def practice(body: str) -> dict[str, list[str]] | None:
    """The practice button's query, or None if the page has no button."""
    found = re.search(r'<a href="([^"]+)" class="btn ([a-z-]+)[^"]*"[^>]*>' + BUTTON, body)
    if found is None:
        return None
    url = html.unescape(found.group(1))
    assert url.startswith("https://mock.example/dashboard/new?")
    return {"class": [found.group(2)], **parse_qs(urlsplit(url).query)}


def page(client: Client, job: Job) -> str:
    return client.get(reverse("job_detail", args=[job.id])).content.decode()


@override_settings(PREP_LINK_TEMPLATE="")
def test_without_a_template_there_is_no_button(signed_in: Client, user: User) -> None:
    assert BUTTON not in page(signed_in, job_for(user))


@override_settings(PREP_LINK_TEMPLATE=TEMPLATE)
def test_the_job_page_links_to_practice_with_the_skills_and_the_gaps(
    signed_in: Client, user: User
) -> None:
    job = job_for(user)
    assert practice(page(signed_in, job)) == {
        "class": ["btn-secondary"],
        "type": ["technical"],
        "role": ["Backend Engineer"],
        "company": ["Northwind Labs"],
        "skills": ["Python,Django,PostgreSQL,Kafka"],
        "source": ["shortlist"],
    }
    fit(user, job, {"r1": "proven", "r2": "missing", "r3": "partial"})
    found = practice(page(signed_in, job))
    assert found is not None and found["gaps"] == ["Django,PostgreSQL,Kafka"]


@override_settings(PREP_LINK_TEMPLATE=TEMPLATE)
def test_the_gaps_come_from_the_newest_report_of_this_user(signed_in: Client, user: User) -> None:
    job = job_for(user)
    fit(user, job, {"r1": "missing", "r2": "missing", "r3": "missing"}, ago=30)
    fit(user, job, {"r1": "proven", "r2": "proven", "r3": "missing"})
    other = User.objects.create_user("bob.practice@example.com")
    fit(other, job, {"r1": "missing", "r2": "missing", "r3": "missing"}, ago=-5)
    found = practice(page(signed_in, job))
    assert found is not None and found["gaps"] == ["Kafka"]


@override_settings(PREP_LINK_TEMPLATE=TEMPLATE)
def test_at_interview_both_pages_make_it_prominent(signed_in: Client, user: User) -> None:
    job = job_for(user)
    application, _ = services.apply(user, job, ["cold_apply"])
    app_page = reverse("application", args=[application.id])

    before = signed_in.get(app_page).content.decode()
    quiet = practice(before)
    assert quiet is not None and quiet["class"] == ["btn-secondary"]
    assert "Interview stage" not in before

    assert services.set_status(application, Application.Status.INTERVIEW)
    fit(user, job, {"r1": "proven", "r2": "partial", "r3": "proven"})
    for body in (signed_in.get(app_page).content.decode(), page(signed_in, job)):
        found = practice(body)
        assert found is not None and found["class"] == ["btn-primary"]
        assert "Interview stage" in body and "Get ready for Northwind Labs" in body
        assert found["gaps"] == ["Django,PostgreSQL"]
        assert '<span class="chip">PostgreSQL</span>' in body
