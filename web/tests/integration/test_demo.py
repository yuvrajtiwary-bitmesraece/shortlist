# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Demo mode (spec 3.2): "Try the demo" signs in as the sample account, every page opens,
nothing can be changed or sent, and the account is rebuilt after a week. Needs Postgres
(CI)."""

from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts import demo
from shortlist.accounts.middleware import SAMPLE_PDF
from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import Run
from shortlist.tracker import followups
from shortlist.tracker.models import Application, Notification

pytestmark = pytest.mark.django_db


@pytest.fixture
def in_demo(client: Client) -> Client:
    assert client.post(reverse("demo")).status_code == 302
    return client


def demo_user() -> User:
    return User.objects.get(email=demo.DEMO_EMAIL)


def test_try_the_demo(client: Client) -> None:
    assert "Try the demo" in client.get("/").content.decode()
    page = client.get(reverse("demo"))
    assert page.status_code == 200
    assert "Open the demo" in page.content.decode()

    response = client.post(reverse("demo"))
    assert response.status_code == 302
    assert response["Location"] == reverse("jobs")
    user = demo_user()
    assert client.session["_auth_user_id"] == str(user.pk)
    assert client.session.get_expiry_age() == 60 * 60  # an hour, not a 30-day row
    assert not user.is_staff and not user.is_superuser
    assert not user.has_usable_password()
    assert user.profile.is_demo

    jobs = client.get(reverse("jobs")).content.decode()
    assert "Leave the demo" in jobs
    assert "Woodgrove Bank" in jobs


def test_switching_into_the_demo_needs_csrf() -> None:
    client = Client(enforce_csrf_checks=True)
    assert client.post(reverse("demo")).status_code == 403
    assert not User.objects.filter(email=demo.DEMO_EMAIL).exists()


def test_off_switch(client: Client, settings: Any) -> None:
    settings.DEMO_ENABLED = False
    assert client.get(reverse("demo")).status_code == 404
    assert client.post(reverse("demo")).status_code == 404
    assert "Try the demo" not in client.get("/").content.decode()


def test_every_page_opens(in_demo: Client) -> None:
    user = demo_user()
    pages = [
        reverse("jobs"),
        reverse("jobs_new"),
        reverse("applications"),
        reverse("notifications"),
        reverse("stats"),
        reverse("settings"),
        reverse("privacy"),
        reverse("key_page", args=["gemini"]),
        reverse("key_page", args=["exa"]),
    ]
    for job in Job.objects.filter(owner=user):
        pages.append(reverse("job_detail", args=[job.id]))
        if job.parsed:
            pages.append(reverse("job_details", args=[job.id]))
        for name in ("job_fit", "job_resume", "job_messages", "job_tracker", "job_referrers",
                     "emails_card"):  # fmt: skip
            pages.append(reverse(name, args=[job.id]))
    for application in Application.objects.filter(user=user):
        pages.append(reverse("application", args=[application.id]))
        pages.append(reverse("application_check", args=[application.id]))
    for run in Run.objects.filter(user=user):
        pages.append(reverse("run_events", args=[run.id]))

    for page in pages:
        response = in_demo.get(page, headers={"HX-Request": "true"} if "/jobs/" in page else {})
        assert response.status_code == 200, page
        assert demo.MESSAGE not in response.content.decode(), page


def test_the_sample_reads_right(in_demo: Client) -> None:
    user = demo_user()
    woodgrove = Job.objects.get(owner=user, company="Woodgrove Bank")
    assert in_demo.get(reverse("job_detail", args=[woodgrove.id])).status_code == 200
    fit = in_demo.get(reverse("job_fit", args=[woodgrove.id])).content.decode()
    assert "88" in fit  # the fit score
    resume = in_demo.get(reverse("job_resume", args=[woodgrove.id])).content.decode()
    assert "Asha_Verma_Woodgrove_Bank_Backend_Engineer_Python.pdf" in resume
    tailspin = Job.objects.get(owner=user, company="Tailspin Toys")
    details = in_demo.get(
        reverse("job_details", args=[tailspin.id]), headers={"HX-Request": "true"}
    )
    assert "Deal-breaker" in details.content.decode()  # from the stored fit report, no AI call
    proseware = Job.objects.get(owner=user, company="Proseware")
    unread = in_demo.get(
        reverse("job_details", args=[proseware.id]), headers={"HX-Request": "true"}
    )
    assert "The demo doesn" in unread.content.decode()
    stats = in_demo.get(reverse("stats"))
    assert stats.status_code == 200
    assert Application.objects.filter(user=user).count() == 5


def test_the_waiting_application_shows_its_next_step(in_demo: Client) -> None:
    waiting = Application.objects.get(user=demo_user(), status="applied")
    assert waiting.next_action == "followup2" and waiting.next_action_at is not None
    page = in_demo.get(reverse("application", args=[waiting.id])).content.decode()
    assert "your last follow-up will be ready" in page
    assert "the days for them have passed" not in page
    # The daily pass writes nothing for the demo, even once a step is due.
    assert followups.due(timezone.now() + timedelta(days=30), 10) == []


def test_writes_are_refused(in_demo: Client) -> None:
    user = demo_user()
    jobs = Job.objects.count()
    response = in_demo.post(
        reverse("jobs_new"),
        {"text": "Backend developer, Python, 2 years.", "url": ""},
        headers={"Referer": "http://testserver/jobs/new"},
    )
    assert response.status_code == 302
    assert response["Location"] == "http://testserver/jobs/new"
    assert Job.objects.count() == jobs
    page = in_demo.get(response["Location"]).content.decode()
    assert "read-only demo" in page

    htmx = in_demo.post(reverse("jobs_new"), {"text": "x"}, headers={"HX-Request": "true"})
    assert htmx.status_code == 200
    assert htmx["HX-Retarget"] == "#demo-notice"

    token = in_demo.post(reverse("ai_token"))
    assert token.status_code == 403
    assert token.json() == {"error": demo.MESSAGE}

    application = Application.objects.filter(user=user).first()
    assert application is not None
    before = application.status
    in_demo.post(reverse("application_status", args=[application.id]), {"status": "offer"})
    application.refresh_from_db()
    assert application.status == before

    in_demo.post(reverse("privacy_delete"), {"confirm": "DELETE"})
    assert User.objects.filter(pk=user.pk).exists()


def test_reading_changes_nothing(in_demo: Client) -> None:
    user = demo_user()
    unread = Notification.objects.filter(user=user, read_at__isnull=True).count()
    assert unread > 0
    assert in_demo.get(reverse("notifications")).status_code == 200  # marks them read...
    assert Notification.objects.filter(user=user, read_at__isnull=True).count() == unread  # ...not


def test_nothing_is_sent(in_demo: Client) -> None:
    user = demo_user()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.route().mock(return_value=httpx.Response(500))
        version = ResumeVersion.objects.filter(user=user).first()
        assert version is not None
        response = in_demo.get(reverse("resume_pdf", args=[version.id]))
        assert response.status_code == 302
        assert response["Location"].endswith(SAMPLE_PDF)
        for job in Job.objects.filter(owner=user):
            in_demo.get(reverse("job_detail", args=[job.id]))
    assert not route.called


def test_the_demo_cant_see_staff_pages(in_demo: Client) -> None:
    assert in_demo.get(reverse("status")).status_code == 404
    assert in_demo.get("/admin/").status_code == 302  # to the admin sign-in


def test_leaving_the_demo(in_demo: Client) -> None:
    response = in_demo.post("/accounts/logout/")
    assert response.status_code == 302
    assert "_auth_user_id" not in in_demo.session


def test_rebuilt_after_a_week() -> None:
    now = timezone.now()
    first = demo.ensure(now)
    assert demo.ensure(now + timedelta(days=6)).pk == first.pk
    rebuilt = demo.ensure(now + timedelta(days=8))
    assert rebuilt.pk != first.pk
    assert User.objects.filter(email=demo.DEMO_EMAIL).count() == 1
    assert Job.objects.filter(owner=rebuilt).count() == 8
    assert not Job.objects.filter(owner_id=first.pk).exists()


def test_the_nightly_clean_up_rebuilds_it_before_a_visitor_has_to_wait(settings: Any) -> None:
    now = timezone.now()
    assert demo.refresh(now) == 0  # nobody has opened it: left to the first visit
    first = demo.ensure(now)
    assert demo.refresh(now + timedelta(days=5)) == 0
    settings.DEMO_ENABLED = False
    assert demo.refresh(now + timedelta(days=6)) == 0
    settings.DEMO_ENABLED = True
    assert demo.refresh(now + timedelta(days=6)) == 1
    assert demo_user().pk != first.pk
    assert demo.ensure(now + timedelta(days=12)).pk == demo_user().pk


def test_signing_in_from_your_own_account(client: Client) -> None:
    riya = User.objects.create_user("riya.demo@example.com")
    client.force_login(riya)
    client.post(reverse("demo"))
    assert client.session["_auth_user_id"] == str(demo_user().pk)
    assert User.objects.filter(pk=riya.pk).exists()
