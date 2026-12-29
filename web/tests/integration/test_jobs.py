# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Jobs and the job page (spec 3.5, 3.6, 3.16): adding a job, its parsed details, the
fit report, the polling fallback, and that nobody can open another user's job or run.
The AI service and job sites are mocked with respx. Needs Postgres (CI)."""

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import jwt
import pytest
import respx
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.common.models import RateCounter
from shortlist.jobs import fetch, services
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.profiles.models import EvidenceItem, Profile, ResumeUpload
from shortlist.profiles.services import get_profile
from shortlist.runs import stale
from shortlist.runs.models import FitReport, Run, RunEvent

pytestmark = pytest.mark.django_db

AI = "http://ai.test"
ATS = Path(__file__).resolve().parent.parent / "fixtures" / "ats"
JOB_TEXT = (
    "Backend Engineer at Northwind Labs, Pune (onsite).\n\n"
    "You will build payment APIs used by Indian merchants.\n\n"
    "Requirements:\n- 4+ years of Python\n- Django and PostgreSQL in production\n"
    "- Experience running services on AWS\n\nNice to have:\n- Kafka\n"
)
PARSED: dict[str, Any] = {
    "title": "Backend Engineer",
    "company": "Northwind Labs",
    "location": "Pune",
    "cities": ["Pune"],
    "work_mode": "onsite",
    "employment_type": "full_time",
    "min_years": 4,
    "max_years": None,
    "seniority": "mid",
    "role_category": "backend",
    "must_have": [
        {"text": "4+ years of Python", "skills": ["Python"]},
        {"text": "Django and PostgreSQL in production", "skills": ["Django", "PostgreSQL"]},
    ],
    "nice_to_have": [{"text": "Kafka", "skills": ["Kafka"]}],
    "education_requirements": [],
    "other_requirements": [],
    "application_questions": [],
    "job_id": None,
}
KNOCKOUTS = [
    {"type": "experience", "detail": "Asks for 4+ years; you have 1.", "severity": "block"},
    {"type": "location", "detail": "Onsite in Pune; your city is Delhi.", "severity": "info"},
]


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.jobs@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.jobs@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def add(user: User, text: str = JOB_TEXT) -> UserJob:
    return services.add_job(user, text=text)


def evidence(user: User, text: str) -> EvidenceItem:
    return EvidenceItem.objects.create(
        user=user, source=EvidenceItem.Source.NOTE, source_ref="Note", text=text
    )


def make_run(user: User, job: Job, status: str = Run.Status.COMPLETED) -> Run:
    return Run.objects.create(
        user=user, job=job, billing=Run.Billing.OWNER, status=status, thread_id="t"
    )


# Adding a job ----------------------------------------------------------------------


def test_pasting_a_job_opens_its_page(signed_in: Client, user: User) -> None:
    response = signed_in.post(reverse("jobs_new"), {"text": JOB_TEXT, "url": ""})
    job = Job.objects.get(owner=user)
    assert response.status_code == 302
    assert response["Location"] == reverse("job_detail", args=[job.id])
    assert job.source == Job.Source.PASTE and job.parsed is None
    assert job.description.startswith("Backend Engineer at Northwind Labs")
    assert UserJob.objects.filter(user=user, job=job, origin=UserJob.Origin.PASTE).exists()


def test_with_htmx_the_browser_is_told_where_to_go(signed_in: Client, user: User) -> None:
    response = signed_in.post(
        reverse("jobs_new"), {"text": JOB_TEXT, "url": ""}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 200
    assert response["HX-Redirect"] == reverse("job_detail", args=[Job.objects.get().id])


def test_form_errors_come_back_as_the_form_alone(signed_in: Client) -> None:
    response = signed_in.post(
        reverse("jobs_new"), {"text": "Python dev", "url": ""}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 422  # HTMX draws a 422 (base.html), not a 400
    body = response.content.decode()
    assert "<html" not in body
    assert 'id="job-form"' in body and "too short" in body
    assert not Job.objects.exists()


def test_the_same_text_twice_is_the_same_job_but_not_across_users(user: User, other: User) -> None:
    first = add(user)
    again = add(user, "  " + JOB_TEXT.replace("\n", "\r\n") + "\n\n\n")  # same after tidying
    theirs = add(other)
    assert first.job_id == again.job_id
    assert theirs.job_id != first.job_id
    assert Job.objects.count() == 2 and UserJob.objects.count() == 2


def test_pasting_it_again_with_its_link_adds_the_link(user: User) -> None:
    link = "https://northwind.example/jobs/42"
    first = add(user)
    again = services.add_job(user, text=JOB_TEXT, url=link)
    assert again.job_id == first.job_id and again.job.url == link
    services.add_job(user, text=JOB_TEXT)  # without it: the link stays
    services.add_job(user, text=JOB_TEXT, url="https://other.example/")  # so does the first one
    assert Job.objects.get().url == link


def test_linkedin_links_ask_for_the_text_and_nothing_is_fetched(signed_in: Client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        response = signed_in.post(
            reverse("jobs_new"), {"text": "", "url": "https://www.linkedin.com/jobs/view/123"}
        )
        assert not mock.calls
    assert response.status_code == 422
    assert "LinkedIn doesn&#x27;t let other sites read its job posts" in response.content.decode()
    assert not Job.objects.exists()


def test_a_greenhouse_link_is_read_through_its_api(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])
    reply = json.loads((ATS / "greenhouse_job.json").read_text("utf-8"))
    with respx.mock:
        respx.get("https://boards-api.greenhouse.io/v1/boards/stripe/jobs/8138044").respond(
            json=reply
        )
        response = signed_in.post(
            reverse("jobs_new"),
            {"text": "", "url": "https://job-boards.greenhouse.io/stripe/jobs/8138044"},
        )
    assert response.status_code == 302
    job = Job.objects.get(owner=user)
    assert (job.source, job.title, job.company, job.location_raw) == (
        Job.Source.URL,
        "Account Executive, AI Sales",
        "Stripe",
        "San Francisco, CA",
    )
    assert job.url == "https://stripe.com/jobs/search?gh_jid=8138044"


ADP_URL = (
    "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
    "?cid=f93572d0-23af-4fc8-978b-3dc51f63c8fa&ccId=19000101_000003&jobId=594166"
    "&source=LR&lang=en_US&jwId=SYS:JW:001"
)
ADP_API = (
    "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/"
    "job-requisitions/594166"
)


def test_an_adp_link_is_read_through_the_data_its_page_reads(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])
    reply = json.loads((ATS / "adp_job.json").read_text("utf-8"))
    with respx.mock:
        route = respx.get(ADP_API).respond(json=reply)
        response = signed_in.post(
            reverse("jobs_new"), {"text": "", "url": ADP_URL}, headers={"HX-Request": "true"}
        )
    assert response.status_code == 200
    job = Job.objects.get(owner=user)
    assert response["HX-Redirect"] == reverse("job_detail", args=[job.id])
    assert route.calls.last.request.url.params["cid"] == "f93572d0-23af-4fc8-978b-3dc51f63c8fa"
    assert (job.source, job.title, job.location_raw, job.url) == (
        Job.Source.URL,
        "Software Engineer",
        "Noida, Uttar Pradesh, IN",
        ADP_URL,
    )
    assert "About Rightsline" in job.description


@pytest.mark.parametrize("charset", ["binary", "utf8mb4", "hex"])
def test_a_text_file_with_an_unknown_charset_is_read(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch, charset: str
) -> None:
    """Servers send "text/plain; charset=binary", which no decoder is called: a 500."""
    page = fetch.Fetched(
        url="https://careers.example.com/job.txt",
        content_type="text/plain",
        body=JOB_TEXT.encode(),
        encoding=charset,
    )
    monkeypatch.setattr(fetch, "fetch", lambda url, **_: page)
    response = signed_in.post(reverse("jobs_new"), {"text": "", "url": page.url})
    assert response.status_code == 302
    assert Job.objects.get(owner=user).source == Job.Source.URL


def test_a_link_that_cant_be_read_says_why_on_the_form(
    signed_in: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page drawn by JavaScript has no job text: the form says so, with a status HTMX
    draws. It used to answer 400, which HTMX ignores, so nothing seemed to happen."""
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])
    shell = "<html><body><div id=app></div><script src=/app.js></script></body></html>"
    with respx.mock:
        respx.get("https://careers.example.com/job/1").respond(
            200, text=shell, headers={"Content-Type": "text/html"}
        )
        response = signed_in.post(
            reverse("jobs_new"),
            {"text": "", "url": "https://careers.example.com/job/1"},
            headers={"HX-Request": "true"},
        )
    assert response.status_code == 422
    body = response.content.decode()
    assert 'id="job-form"' in body and "find the job text on that page" in body
    assert not Job.objects.exists()


def test_every_page_says_when_a_request_fails(signed_in: Client) -> None:
    """422 is drawn; other failures show the box static/js/app.js fills in."""
    body = signed_in.get(reverse("jobs_new")).content.decode()
    config = re.search(r"name=\"htmx-config\" content='([^']+)'", body)
    assert config is not None
    handling = json.loads(config.group(1))["responseHandling"]
    assert handling.index({"code": "422", "swap": True}) < handling.index(
        {"code": "[45]..", "swap": False, "error": True}
    )
    assert "js/app" in body
    assert 'id="request-error"' in body and " hidden>" in body


def test_adding_jobs_has_a_per_minute_limit(user: User) -> None:
    for _ in range(ratelimit.JOB_ADDS.max_hits):
        ratelimit.hit(user, ratelimit.JOB_ADDS)
    with pytest.raises(services.JobInputError) as caught:
        add(user)
    assert caught.value.message == services.TOO_MANY_ADDS


# The job page ----------------------------------------------------------------------


def test_job_pages_need_sign_in(client: Client, user: User) -> None:
    job = add(user).job
    for url in (reverse("jobs"), reverse("job_detail", args=[job.id])):
        response = client.get(url)
        assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_job_page_loads_details_and_asks_for_evidence_first(signed_in: Client, user: User) -> None:
    job = add(user).job
    body = signed_in.get(reverse("job_detail", args=[job.id])).content.decode()
    assert f'hx-get="{reverse("job_details", args=[job.id])}"' in body
    assert "Your profile has no evidence yet" in body
    assert 'id="run"' not in body


def test_job_page_with_evidence_has_the_run_panel(signed_in: Client, user: User) -> None:
    job = add(user).job
    evidence(user, "Built a Django REST API on PostgreSQL")
    body = signed_in.get(reverse("job_detail", args=[job.id])).content.decode()
    assert f'data-job-id="{job.id}"' in body
    assert f'data-ai-url="{settings.AI_BASE_URL}"' in body
    assert "Check my fit" in body and "data-run-id" not in body


def test_details_come_from_the_ai_service_with_this_users_deal_breakers(
    signed_in: Client, user: User
) -> None:
    job = add(user).job
    reply = {"parsed": PARSED, "parsed_model": "fake", "cached": False, "knockouts": KNOCKOUTS}
    with respx.mock:
        route = respx.post(f"{AI}/v1/jobs/parse").respond(json=reply)
        response = signed_in.get(reverse("job_details", args=[job.id]))
    sent = route.calls.last.request
    assert json.loads(sent.content) == {"job_id": str(job.id), "user_id": str(user.pk)}
    claims = jwt.decode(
        sent.headers["Authorization"].removeprefix("Bearer "),
        settings.AI_JWT_SECRET,
        algorithms=["HS256"],
        audience="shortlist-ai",
        issuer="shortlist-web",
    )
    assert claims["scope"] == "internal"
    body = response.content.decode()
    assert "<html" not in body
    assert "Northwind Labs" in body and "Mid-level" in body and "4+ years" in body
    assert "Deal-breaker</span> Asks for 4+ years; you have 1." in body
    assert "Django and PostgreSQL in production" in body and "Kafka" in body


def test_deal_breakers_are_asked_for_once_until_the_profile_changes(
    signed_in: Client, user: User
) -> None:
    """A parsed job with no fit report asked the AI service on every visit (waking it, a
    couple of seconds of CPU when cold) for a list that only changes with the profile."""
    job = add(user).job
    Job.objects.filter(pk=job.pk).update(parsed=PARSED)
    reply = {"parsed": PARSED, "parsed_model": "fake", "cached": True, "knockouts": KNOCKOUTS}
    page = reverse("job_details", args=[job.id])
    with respx.mock:
        route = respx.post(f"{AI}/v1/jobs/parse").respond(json=reply)
        for _ in range(3):
            body = signed_in.get(page).content.decode()
        assert route.call_count == 1
        assert "Deal-breaker</span> Asks for 4+ years; you have 1." in body  # the kept list
        profile = get_profile(user)
        profile.full_name = "Asha Verma"
        profile.save()  # a new degree or city can change the list: ask again
        signed_in.get(page)
        assert route.call_count == 2
        signed_in.get(page)
        assert route.call_count == 2


def test_a_first_read_shows_the_title_and_refreshes_the_cards(
    signed_in: Client, user: User
) -> None:
    """A pasted job said "Untitled job" and "Find people at this company" until a reload."""
    import httpx

    job = add(user).job
    reply = {"parsed": PARSED, "parsed_model": "fake", "cached": False, "knockouts": []}

    def ai_reads(_request: httpx.Request) -> httpx.Response:
        # As the AI service does: the parse saved, the empty display fields filled in.
        Job.objects.filter(pk=job.pk).update(
            parsed=PARSED, title="Backend Engineer", company="Northwind Labs"
        )
        return httpx.Response(200, json=reply)

    with respx.mock:
        respx.post(f"{AI}/v1/jobs/parse").mock(side_effect=ai_reads)
        first = signed_in.get(reverse("job_details", args=[job.id]))
        again = signed_in.get(reverse("job_details", args=[job.id]))
    assert first["HX-Trigger"] == "job-changed"
    body = first.content.decode()
    assert '<div id="job-head" hx-swap-oob="true">' in body
    assert "Backend Engineer</h1>" in body and "Northwind Labs" in body
    assert "HX-Trigger" not in again and "job-head" not in again.content.decode()


def test_a_failed_parse_offers_a_retry_and_isnt_counted(signed_in: Client, user: User) -> None:
    job = add(user).job
    with respx.mock:
        route = respx.post(f"{AI}/v1/jobs/parse").respond(502, json={"detail": "upstream"})
        for _ in range(3):  # pressing "Try again" during an outage
            body = signed_in.get(reverse("job_details", args=[job.id])).content.decode()
        assert route.call_count == 3
    assert "Our AI service didn&#x27;t answer" in body
    assert f'hx-get="{reverse("job_details", args=[job.id])}"' in body and "Try again" in body
    used = RateCounter.objects.get(user=user, bucket=ratelimit.JOB_PARSES.bucket)
    assert used.count == 0


def test_the_daily_parse_limit_counts_only_new_parses(signed_in: Client, user: User) -> None:
    fresh = add(user).job
    parsed = add(user, JOB_TEXT + "\nA second post.").job
    Job.objects.filter(pk=parsed.pk).update(parsed=PARSED)
    for _ in range(ratelimit.JOB_PARSES.max_hits):
        ratelimit.hit(user, ratelimit.JOB_PARSES)
    reply = {"parsed": PARSED, "parsed_model": "fake", "cached": True, "knockouts": []}
    with respx.mock:
        route = respx.post(f"{AI}/v1/jobs/parse").respond(json=reply)
        refused = signed_in.get(reverse("job_details", args=[fresh.id])).content.decode()
        assert not route.called
        cached = signed_in.get(reverse("job_details", args=[parsed.id])).content.decode()
        assert route.call_count == 1
    assert "read today&#x27;s 10 free new jobs" in refused
    assert "Add your free Gemini key" in refused and "/keys/gemini" in refused
    assert "Northwind Labs" in cached


def test_your_own_gemini_key_lifts_the_daily_parse_limit(signed_in: Client, user: User) -> None:
    fresh = add(user).job
    for _ in range(ratelimit.JOB_PARSES.max_hits):
        ratelimit.hit(user, ratelimit.JOB_PARSES)
    keys.save(user, "gemini", "gemini-own-key-not-real-1234", now=timezone.now())
    reply = {"parsed": PARSED, "parsed_model": "fake", "cached": False, "knockouts": []}
    with respx.mock:
        route = respx.post(f"{AI}/v1/jobs/parse").respond(json=reply)
        page = signed_in.get(reverse("job_details", args=[fresh.id])).content.decode()
    assert route.call_count == 1 and "Northwind Labs" in page
    used = RateCounter.objects.get(user=user, bucket=ratelimit.JOB_PARSES.bucket)
    assert used.count == ratelimit.JOB_PARSES.max_hits  # nothing more was counted


def test_fit_report_shows_the_users_own_evidence_only(
    signed_in: Client, user: User, other: User
) -> None:
    job = add(user).job
    mine = evidence(user, "Built a Django REST API on PostgreSQL for 2,000 daily users")
    theirs = evidence(other, "Ran Kafka clusters at a bank")
    run = make_run(user, job)
    FitReport.objects.create(
        run=run,
        score=38,
        recommendation=FitReport.Recommendation.SKIP,
        summary="Strong on Django; short on years.",
        knockouts=[KNOCKOUTS[0]],
        requirements=[
            {
                "id": "r1",
                "kind": "must",
                "text": "Django and PostgreSQL in production",
                "status": "proven",
                "evidence_ids": [str(mine.id), "not-a-uuid"],
                "note": "",
            },
            {
                "id": "r2",
                "kind": "nice",
                "text": "Kafka",
                "status": "partial",
                "evidence_ids": [str(theirs.id)],  # can't happen; must not leak if it does
                "note": "Some streaming work.",
            },
        ],
    )
    body = signed_in.get(reverse("job_fit", args=[job.id])).content.decode()
    assert "38<span" in body and "Probably skip this one" in body
    assert "Strong on Django; short on years." in body
    assert "Built a Django REST API on PostgreSQL" in body
    assert "Ran Kafka clusters" not in body
    assert "Partly" in body and "Some streaming work." in body


def test_the_last_report_stays_when_a_newer_check_stops_early(
    signed_in: Client, user: User
) -> None:
    job = add(user).job
    evidence(user, "Built a Django REST API on PostgreSQL")
    FitReport.objects.create(
        run=make_run(user, job), score=72, recommendation="apply", summary="Strong on Django."
    )
    newer = make_run(user, job, Run.Status.RUNNING)
    url = reverse("job_detail", args=[job.id])
    assert "Strong on Django." not in signed_in.get(url).content.decode()  # its own is coming
    Run.objects.filter(pk=newer.pk).update(status=Run.Status.FAILED)
    # As the list's score and the page before a reload show it.
    assert "Strong on Django." in signed_in.get(url).content.decode()
    assert "Strong on Django." in signed_in.get(f"{url}/fit").content.decode()


def test_no_report_yet_renders_nothing(signed_in: Client, user: User) -> None:
    job = add(user).job
    make_run(user, job, Run.Status.FAILED)
    page = signed_in.get(reverse("job_fit", args=[job.id])).content.decode()
    assert page.startswith('<div id="run-access"')  # nothing before the out-of-band parts


def test_the_free_runs_line_follows_a_finished_check(signed_in: Client, user: User) -> None:
    """The page went on saying "1 free run left." after the check that used it."""
    job = add(user).job
    evidence(user, "Built an API in Python")
    make_run(user, job, Run.Status.COMPLETED)
    page = signed_in.get(reverse("job_detail", args=[job.id])).content.decode()
    assert '<div id="run-access"><p class="run-access">' in page
    assert "Add your free Gemini key" not in page
    get_profile(user)
    Profile.objects.filter(user=user).update(trial_runs_left=0)
    parts = signed_in.get(reverse("job_fit", args=[job.id])).content.decode()
    line, key = parts.split('<div id="run-key" hx-swap-oob="innerHTML">')
    assert "used your" in line and "alert-warning" in line
    assert "btn-primary" in key and quote(reverse("job_detail", args=[job.id]), safe="") in key


def test_a_paused_run_shows_its_question_on_the_job_page(signed_in: Client, user: User) -> None:
    job = add(user).job
    evidence(user, "Built a Django REST API on PostgreSQL")
    run = make_run(user, job, Run.Status.AWAITING_INPUT)
    RunEvent.objects.create(run=run, seq=1, type="step_started", message="Reading your profile")
    RunEvent.objects.create(
        run=run,
        seq=2,
        type="awaiting_input",
        step="knockout_gate",
        message="Waiting for you",
        data={
            "question": "This job asks for 4+ years. Prepare anyway?",
            "knockouts": KNOCKOUTS[:1],
        },
    )
    body = signed_in.get(reverse("job_detail", args=[job.id])).content.decode()
    assert f'data-run-id="{run.id}"' in body and 'data-run-status="awaiting_input"' in body
    assert 'data-last-seq="2"' in body
    assert "This job asks for 4+ years. Prepare anyway?" in body
    assert 'data-decision="yes"' in body and 'data-decision="no"' in body
    assert re.search(r'data-action="start"\s+hidden', body)  # no second run while paused


# Polling fallback ------------------------------------------------------------------


def test_polling_returns_new_events_and_re_arms(signed_in: Client, user: User) -> None:
    run = make_run(user, add(user).job, Run.Status.RUNNING)
    for seq, message in enumerate(["Reading your profile", "Reading the job", "Checking"], 1):
        RunEvent.objects.create(run=run, seq=seq, type="progress", message=message)
    response = signed_in.get(reverse("run_events", args=[run.id]), {"after": "1"})
    body = response.content.decode()
    assert 'hx-swap-oob="beforeend:#timeline"' in body
    assert "Reading your profile" not in body
    assert 'data-seq="2"' in body and 'data-seq="3"' in body
    assert f"{reverse('run_events', args=[run.id])}?after=3" in body
    assert "every 1500ms" in body
    assert "HX-Trigger" not in response


def test_polling_stops_and_shows_the_question_when_paused(signed_in: Client, user: User) -> None:
    run = make_run(user, add(user).job, Run.Status.AWAITING_INPUT)
    RunEvent.objects.create(
        run=run,
        seq=1,
        type="awaiting_input",
        message="Waiting for you",
        data={"question": "This is a senior role. Prepare anyway?", "knockouts": []},
    )
    response = signed_in.get(reverse("run_events", args=[run.id]), {"after": "nonsense"})
    body = response.content.decode()
    assert json.loads(response["HX-Trigger"]) == {"run-stopped": {"status": "awaiting_input"}}
    assert "This is a senior role. Prepare anyway?" in body
    assert "every 1500ms" not in body


def test_polling_a_finished_run_says_it_stopped(signed_in: Client, user: User) -> None:
    run = make_run(user, add(user).job, Run.Status.COMPLETED)
    response = signed_in.get(reverse("run_events", args=[run.id]), {"after": "0"})
    assert json.loads(response["HX-Trigger"]) == {"run-stopped": {"status": "completed"}}


@pytest.mark.parametrize(("age_s", "every"), [(30, "1500ms"), (200, "3s"), (320, "6s")])
def test_polling_slows_down_as_a_run_ages(
    signed_in: Client, user: User, age_s: int, every: str
) -> None:
    run = make_run(user, add(user).job, Run.Status.RUNNING)
    Run.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(seconds=age_s))
    body = signed_in.get(reverse("run_events", args=[run.id])).content.decode()
    assert f'hx-trigger="every {every}"' in body


def test_a_run_that_stopped_moving_is_closed_and_its_free_run_returned(
    signed_in: Client, user: User
) -> None:
    """A function Vercel stopped leaves its run "running"; polling used to ask forever."""
    run = Run.objects.create(
        user=user,
        job=add(user).job,
        billing=Run.Billing.TRIAL,
        status=Run.Status.RUNNING,
        thread_id="t",
        trial_reserved=True,
    )
    Run.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(minutes=11))
    left = get_profile(user).trial_runs_left

    response = signed_in.get(reverse("run_events", args=[run.id]))

    assert json.loads(response["HX-Trigger"]) == {
        "run-stopped": {"status": "failed", "message": stale.STALE}
    }
    assert "hx-get" not in response.content.decode()  # the poller is disarmed
    run.refresh_from_db()
    assert (run.status, run.error_code, run.trial_reserved) == ("failed", "stale", False)
    assert run.finished_at is not None
    assert get_profile(user).trial_runs_left == left + 1
    # A second look changes nothing more.
    signed_in.get(reverse("run_events", args=[run.id]))
    assert get_profile(user).trial_runs_left == left + 1


@pytest.mark.parametrize(
    ("status", "code", "why"),
    [
        (Run.Status.CANCELLED, "unanswered", stale.UNANSWERED),
        (Run.Status.FAILED, "stale", stale.STALE),
        (Run.Status.FAILED, "background", "Shortlist couldn't prepare this."),
    ],
)
def test_a_run_closed_from_outside_says_why_on_the_page(
    signed_in: Client, user: User, status: str, code: str, why: str
) -> None:
    # Its timeline ends on "Does this look right?", so the page kept "Waiting for you".
    evidence(user, "Built it.")
    job = add(user).job
    run = make_run(user, job, status)
    page = reverse("job_detail", args=[job.id])
    assert 'role="alert" hidden></p>' in signed_in.get(page).content.decode()

    Run.objects.filter(pk=run.pk).update(error_code=code, error_message=why)

    assert f'role="alert" >{escape(why)}</p>' in signed_in.get(page).content.decode()
    polled = signed_in.get(reverse("run_events", args=[run.id]))
    assert json.loads(polled["HX-Trigger"])["run-stopped"] == {"status": status, "message": why}
    # A run that failed by itself has the reason in its timeline: not shown twice.
    Run.objects.filter(pk=run.pk).update(error_code="timeout")
    assert 'role="alert" hidden></p>' in signed_in.get(page).content.decode()


# Isolation and the database --------------------------------------------------------


def test_nobody_can_open_another_users_job_or_run(signed_in: Client, other: User) -> None:
    theirs = add(other).job
    run = make_run(other, theirs)
    for name in ("job_detail", "job_details", "job_fit"):
        assert signed_in.get(reverse(name, args=[theirs.id])).status_code == 404
    assert signed_in.get(reverse("run_events", args=[run.id])).status_code == 404


def test_inbox_lists_jobs_with_their_latest_score_in_constant_queries(
    signed_in: Client, user: User
) -> None:
    first = add(user).job
    old = make_run(user, first)
    FitReport.objects.create(run=old, score=40, recommendation="stretch")
    Run.objects.filter(pk=old.pk).update(created_at=old.created_at - timedelta(hours=1))
    new = make_run(user, first)
    FitReport.objects.create(run=new, score=72, recommendation="apply")
    signed_in.get(reverse("jobs"))  # warm up: the first request can touch the session
    with CaptureQueriesContext(connection) as one:
        body = signed_in.get(reverse("jobs")).content.decode()
    assert "72/100" in body and "40/100" not in body
    for i in range(4):
        add(user, f"{JOB_TEXT}\nPost {i}.")
    with CaptureQueriesContext(connection) as five:
        body = signed_in.get(reverse("jobs")).content.decode()
    assert len(five) == len(one)
    assert body.count("Not checked") == 4


def test_one_active_run_per_user_is_enforced_by_the_database(user: User, other: User) -> None:
    job = add(user).job
    make_run(user, job, Run.Status.RUNNING)
    make_run(user, job, Run.Status.COMPLETED)  # finished runs don't count
    make_run(user, job, Run.Status.AWAITING_INPUT)  # a paused run doesn't hold the slot
    make_run(other, add(other).job, Run.Status.QUEUED)  # per user
    with pytest.raises(IntegrityError), transaction.atomic():
        make_run(user, job, Run.Status.QUEUED)


def test_event_numbers_are_unique_per_run(user: User) -> None:
    run = make_run(user, add(user).job)
    RunEvent.objects.create(run=run, seq=1, type="progress")
    with pytest.raises(IntegrityError), transaction.atomic():
        RunEvent.objects.create(run=run, seq=1, type="progress")


@pytest.mark.parametrize("status", [Run.Status.AWAITING_INPUT, Run.Status.FAILED])
def test_a_resume_saved_since_the_check_offers_a_new_one(
    signed_in: Client, user: User, status: str
) -> None:
    """The draft waiting for review was written from the old lines, and there was no way
    to start over."""
    user_job = add(user)
    run = make_run(user, user_job.job, status)
    upload = ResumeUpload.objects.create(
        user=user, sha256="0" * 64, page_count=1, confirmed_at=run.created_at
    )
    evidence(user, "Built an API in Python")
    path = reverse("job_detail", args=[user_job.job_id])
    said = "You've saved your resume again since this check started"
    assert said not in signed_in.get(path).content.decode()
    ResumeUpload.objects.filter(pk=upload.pk).update(
        confirmed_at=run.created_at + timedelta(minutes=5)
    )
    page = signed_in.get(path).content.decode()
    assert said in page
    button = page[page.index('data-action="start"') :]
    assert "hidden" not in button[: button.index(">")]
