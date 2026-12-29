# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Privacy (spec 7): the public privacy page, export my data, and delete everything
(rows, Storage objects, LangGraph checkpoints, usage counts, then sign-out). Storage
is mocked with respx. Needs Postgres (CI)."""

import json
import secrets
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from django.db import connection
from django.test import Client
from django.utils import timezone
from django.utils.html import escape

from shortlist.accounts.models import User
from shortlist.emails.models import EmailContact
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.outreach.models import OutreachDraft
from shortlist.privacy.services import JobBusy, JobDeleteFailed, StillWorking
from shortlist.profiles.models import EvidenceItem, Profile
from shortlist.profiles.services import get_profile
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import FitReport, LlmUsageDaily, Run
from shortlist.tracker.models import Application, Notification

from .test_jobs import JOB_TEXT, add
from .test_referrers import found
from .test_resumes import _resume

pytestmark = pytest.mark.django_db

BUCKET = "https://projectref.storage.supabase.co/storage/v1/s3/pdfs"
EXA_KEY = "exa-test-key-not-real-1234abcd"


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.privacy@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.privacy@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture
def storage(settings: Any) -> Any:
    settings.STORAGE_S3_ENDPOINT = "https://projectref.storage.supabase.co/storage/v1/s3"
    settings.STORAGE_S3_REGION = "ap-south-1"
    settings.STORAGE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.STORAGE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_BUCKET = "pdfs"
    return settings


def everything(user: User) -> ResumeVersion:
    """A user with a profile, a phone, a key, an approved resume with a PDF and a share
    link, and some AI usage under their own key."""
    profile = get_profile(user)
    profile.full_name = "Asha Verma"
    profile.phone = "+91 98765 43210"
    profile.save()
    keys.save(user, "exa", EXA_KEY, now=timezone.now())
    _, _, version = _resume(user, run_status=Run.Status.COMPLETED, status="approved")
    version.share_token = secrets.token_urlsafe(16)  # 22 characters, unique per user
    version.save(update_fields=["share_token"])
    LlmUsageDaily.objects.create(
        pacific_date=timezone.now().date(), key_owner=str(user.pk), model="m", requests=3
    )
    return version


def test_the_privacy_page_is_public(client: Client) -> None:
    page = client.get("/privacy").content.decode()
    for text in (
        "What Shortlist keeps, and why",
        "The data map",
        "Your resume PDF",
        "Nobody: the file is never stored",
        "Google says the content sent may be used to improve its products",
        "Sign in to download your data or delete everything.",
    ):
        assert text in page, text
    assert 'action="/privacy/export"' not in page


def test_signed_in_the_page_has_the_controls(signed_in: Client) -> None:
    page = signed_in.get("/privacy").content.decode()
    assert 'action="/privacy/export"' in page and 'href="/privacy/delete"' in page
    assert 'href="/privacy"' in signed_in.get("/settings").content.decode()


def test_export_and_delete_need_sign_in(client: Client) -> None:
    for path in ("/privacy/export", "/privacy/delete"):
        response = client.post(path)
        assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_export_is_a_post(signed_in: Client) -> None:
    assert signed_in.get("/privacy/export").status_code == 405


def test_the_export_has_everything_and_no_secrets(
    signed_in: Client, user: User, other: User
) -> None:
    version = everything(user)
    everything(other)
    ReferrerSearch.objects.create(user=user, company_domain="northwind.example", steps={"k": 1})
    response = signed_in.post("/privacy/export")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Content-Disposition"].startswith('attachment; filename="shortlist-export-')
    assert response["Cache-Control"] == "no-store"
    body = response.content.decode()
    data = json.loads(body)
    assert data["format"] == 1 and data["account"]["email"] == user.email
    assert data["profile"]["full_name"] == "Asha Verma"
    assert data["profile"]["phone"] == "+91 98765 43210"  # theirs, readable
    assert "phone_enc" not in data["profile"]
    assert data["evidence"] and all("embedding" not in e for e in data["evidence"])
    assert len(data["jobs"]) == 1 and data["jobs"][0]["job"]["description"]
    assert len(data["runs"]) == 1 and len(data["resumes"]) == 1
    assert "share_token" not in data["resumes"][0]
    assert version.share_token and version.share_token not in body
    assert data["resume_uploads"] == []  # none here; the key is there
    assert [s["company_domain"] for s in data["searches"]] == ["northwind.example"]
    assert data["keys"] == [
        {
            "provider": "exa",
            "last4": "abcd",
            "status": "ok",
            "created_at": data["keys"][0]["created_at"],
        }
    ]
    credential = ApiCredential.objects.get(user=user)
    assert credential.ciphertext not in body and EXA_KEY not in body
    # Only this user's rows.
    assert str(other.pk) not in body and other.email not in body
    assert SecurityEvent.objects.filter(user=user, type="export").count() == 1


def test_delete_asks_for_the_word(signed_in: Client, user: User) -> None:
    page = signed_in.get("/privacy/delete").content.decode()
    assert "Delete everything" in page and "It can't be undone." in page
    response = signed_in.post("/privacy/delete", {"confirm": "yes"})
    assert "Type &quot;delete&quot; to confirm." in response.content.decode()
    assert User.objects.filter(pk=user.pk).exists()


def _checkpoint_table() -> None:
    """A stand-in for the AI service's LangGraph table (it isn't in web's test DB)."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE IF NOT EXISTS checkpoints (thread_id text NOT NULL)")


def _checkpoints() -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT thread_id FROM checkpoints ORDER BY thread_id")
        return [row[0] for row in cursor.fetchall()]


@respx.mock
def test_delete_everything_removes_it_all_and_signs_out(
    signed_in: Client, user: User, other: User, storage: Any
) -> None:
    version = everything(user)
    others = everything(other)
    _checkpoint_table()
    mine, theirs = str(version.run_id), str(others.run_id)
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO checkpoints VALUES (%s), (%s)", [mine, theirs])
    pdf = respx.delete(f"{BUCKET}/{version.pdf_path}").respond(204)
    user_id = user.pk
    ReferrerSearch.objects.create(
        user=user,
        job=version.job,
        company_domain="northwind.example",
        steps={"kind": "find", "steps": [{"step": "Kavya Rao", "kept": 1}]},
        cost_usd_micros=35_000,
    )

    response = signed_in.post("/privacy/delete", {"confirm": " Delete "})

    assert response.status_code == 302 and response["Location"] == "/"
    assert pdf.called and len(respx.calls) == 1  # only their own PDF
    assert not User.objects.filter(pk=user_id).exists()
    for model in (Profile, UserJob, Run, ResumeVersion, EvidenceItem, ApiCredential):
        assert not model.objects.filter(user_id=user_id).exists(), model.__name__
    assert not Job.objects.filter(owner_id=user_id).exists()  # the jobs they pasted
    assert not SecurityEvent.objects.filter(user_id=user_id).exists()
    assert not LlmUsageDaily.objects.filter(key_owner=str(user_id)).exists()
    assert _checkpoints() == [theirs]
    # What Shortlist's Exa key spent stays on this month's budget, and nothing else does.
    kept = ReferrerSearch.objects.get()
    assert (kept.user_id, kept.job_id, kept.steps) == (None, None, {})
    assert (kept.company_domain, kept.cost_usd_micros) == ("northwind.example", 35_000)
    # The other user is untouched.
    assert Run.objects.filter(user=other).count() == 1
    assert LlmUsageDaily.objects.filter(key_owner=str(other.pk)).exists()
    # Signed out: the app sends them to sign in.
    assert "/accounts/login" in signed_in.get("/jobs/")["Location"]


@respx.mock
@pytest.mark.parametrize("reply", [httpx.Response(403), httpx.ConnectTimeout("slow")])
def test_if_storage_refuses_nothing_is_deleted(
    signed_in: Client, user: User, storage: Any, reply: Any
) -> None:
    version = everything(user)
    route = respx.delete(f"{BUCKET}/{version.pdf_path}")
    if isinstance(reply, Exception):
        route.mock(side_effect=reply)
    else:
        route.mock(return_value=reply)
    response = signed_in.post("/privacy/delete", {"confirm": "delete"})
    assert "so nothing was deleted" in response.content.decode()
    assert User.objects.filter(pk=user.pk).exists()
    assert ResumeVersion.objects.filter(pk=version.pk).exists()
    assert signed_in.get("/jobs/").status_code == 200  # still signed in


def test_without_files_storage_isnt_needed(signed_in: Client, user: User) -> None:
    get_profile(user)
    response = signed_in.post("/privacy/delete", {"confirm": "delete"})
    assert response.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()


# --- Deleting one job (delta 2026-12-09) ---


def _work_for(user: User, job: Job) -> None:
    """What Shortlist makes for a job: people found (and what Exa charged for it), an
    email, a draft, the application and notifications about it."""
    found(user, job)
    EmailContact.objects.create(
        user=user, job=job, email="careers@northwind.example", source=EmailContact.Source.INBOX
    )
    OutreachDraft.objects.create(
        user=user, job=job, kind=OutreachDraft.Kind.CONNECTION_NOTE, body="Hi"
    )
    application = Application.objects.create(user=user, job=job, applied_at=timezone.now())
    for url in (
        f"/jobs/{job.id}",
        f"/jobs/{job.id}#tracker",
        f"/applications/{application.id}",
        f"/applications/{application.id}/check",  # "Did you hear back?" (followups.py)
        f"/applications/{application.id}#followups",
    ):
        Notification.objects.create(user=user, kind="followup", text="Follow up", url=url)
    ReferrerSearch.objects.filter(user=user, job=job).update(cost_usd_micros=35_000)


@respx.mock
def test_deleting_a_job_removes_everything_made_for_it(
    signed_in: Client, user: User, other: User, storage: Any
) -> None:
    version = everything(user)
    job = version.job
    _work_for(user, job)
    Notification.objects.create(user=user, kind="other", text="Hi", url="/jobs/")
    theirs = everything(other)
    _checkpoint_table()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO checkpoints VALUES (%s), (%s)", [str(version.run_id), str(theirs.run_id)]
        )
    pdf = respx.delete(f"{BUCKET}/{version.pdf_path}").respond(204)
    spent = referrers.exa_spent_micros(timezone.now())

    response = signed_in.post(
        f"/jobs/{job.id}/delete", {"from": "list"}, headers={"HX-Request": "true"}
    )

    # That was their only job: the list becomes "No jobs yet." and "Waiting on you" is redrawn.
    assert response.status_code == 200 and response["HX-Retarget"] == "#job-list"
    page = response.content.decode()
    assert "No jobs yet." in page and 'id="todo" hx-swap-oob="true"' in page
    assert pdf.called and len(respx.calls) == 1
    assert not Job.objects.filter(pk=job.pk).exists()  # a pasted job is theirs alone
    for model in (UserJob, Run, ResumeVersion, ReferrerCandidate, EmailContact, OutreachDraft,
                  Application):  # fmt: skip
        assert not model.objects.filter(user=user).exists(), model.__name__
    assert list(Notification.objects.filter(user=user).values_list("url", flat=True)) == ["/jobs/"]
    assert _checkpoints() == [str(theirs.run_id)]
    # What Shortlist's Exa key spent stays counted: the search is kept, without the job.
    assert referrers.exa_spent_micros(timezone.now()) == spent == 35_000
    assert ReferrerSearch.objects.get(user=user).job is None
    # The other user is untouched.
    assert Run.objects.filter(user=other).count() == 1
    assert UserJob.objects.filter(user=other).exists()


def test_from_the_list_only_the_row_goes_while_others_remain(signed_in: Client, user: User) -> None:
    gone, kept = add(user), add(user, JOB_TEXT.replace("Northwind Labs", "Contoso"))
    now = timezone.now()
    gone_check, kept_check = (
        Application.objects.create(
            user=user,
            job=user_job.job,
            applied_at=now - timedelta(days=5),
            next_action=Application.Action.CHECK,
            next_action_at=now - timedelta(hours=1),
        ).id
        for user_job in (gone, kept)
    )
    response = signed_in.post(
        f"/jobs/{gone.job_id}/delete", {"from": "list"}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 200 and "HX-Retarget" not in response
    page = response.content.decode()
    # The row swaps out by itself; "Waiting on you" comes along, without the job's check.
    assert page.count('hx-swap-oob="true"') == 1 and "No jobs yet." not in page
    assert str(gone_check) not in page and str(kept_check) in page
    assert UserJob.objects.filter(pk=kept.pk).exists()


def test_from_the_job_page_it_goes_back_to_the_list(signed_in: Client, user: User) -> None:
    user_job = add(user)
    response = signed_in.post(f"/jobs/{user_job.job_id}/delete", headers={"HX-Request": "true"})
    assert response["HX-Redirect"] == "/jobs/"
    page = signed_in.get("/jobs/").content.decode()
    assert escape(f"Deleted “{user_job.job.display_title}”.") in page
    assert not Job.objects.filter(pk=user_job.job_id).exists()


def test_a_shared_earlybird_job_stays_for_everyone_else(
    signed_in: Client, user: User, other: User
) -> None:
    job = Job.objects.create(
        source=Job.Source.EARLYBIRD,
        description="Backend Engineer at Northwind Labs",
        description_sha256="0" * 64,
        company="Northwind Labs",
    )
    for who in (user, other):
        UserJob.objects.create(user=who, job=job, origin=UserJob.Origin.EARLYBIRD)
        _work_for(who, job)
    signed_in.post(f"/jobs/{job.id}/delete", {"from": "list"}, headers={"HX-Request": "true"})
    assert Job.objects.filter(pk=job.pk).exists()
    assert not UserJob.objects.filter(user=user).exists()
    for model in (ReferrerCandidate, EmailContact, OutreachDraft, Application, Notification):
        assert not model.objects.filter(user=user).exists(), model.__name__
        assert model.objects.filter(user=other, **({} if model is Notification else {"job": job}))
    assert ReferrerSearch.objects.get(user=user).job is None
    assert ReferrerSearch.objects.get(user=other).job == job


def test_a_job_being_prepared_isnt_deleted_until_its_done(signed_in: Client, user: User) -> None:
    user_job = add(user)
    run = Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.OWNER, status=Run.Status.RUNNING,
        thread_id="t", started_at=timezone.now(),
    )  # fmt: skip
    response = signed_in.post(f"/jobs/{user_job.job_id}/delete", headers={"HX-Request": "true"})
    assert response["HX-Retarget"] == "#demo-notice"
    assert escape(JobBusy.message) in response.content.decode()
    assert Job.objects.filter(pk=user_job.job_id).exists()
    # A run that stopped moving 10 minutes ago doesn't hold it up; a free run that was
    # waiting for an answer goes back.
    Run.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(minutes=11))
    Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.TRIAL, status=Run.Status.AWAITING_INPUT,
        thread_id="t2", trial_reserved=True,
    )  # fmt: skip
    left = get_profile(user).trial_runs_left
    signed_in.post(f"/jobs/{user_job.job_id}/delete", headers={"HX-Request": "true"})
    assert not Job.objects.filter(pk=user_job.job_id).exists()
    assert get_profile(user).trial_runs_left == left + 1


def test_everything_isnt_deleted_under_a_run_still_going(signed_in: Client, user: User) -> None:
    """What the run wrote afterwards (a PDF, the AI's working notes) stayed for good."""
    run = Run.objects.create(
        user=user, job=add(user).job, billing=Run.Billing.OWNER, status=Run.Status.RUNNING,
        thread_id="t", started_at=timezone.now(),
    )  # fmt: skip
    page = signed_in.post("/privacy/delete", {"confirm": "delete"}).content.decode()
    assert escape(StillWorking.message) in page
    assert User.objects.filter(pk=user.pk).exists()
    Run.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(minutes=11))
    assert signed_in.post("/privacy/delete", {"confirm": "delete"}).status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()


def test_deleting_a_job_keeps_a_free_run_its_fit_report_used(signed_in: Client, user: User) -> None:
    """Security audit, 2026-12-09: refunding it after the fit check let one account get
    fit checks on Shortlist's key without end, by deleting the job each time."""
    user_job = add(user)
    run = Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.TRIAL, status=Run.Status.AWAITING_INPUT,
        thread_id="t", trial_reserved=True,
    )  # fmt: skip
    FitReport.objects.create(run=run, score=30, recommendation=FitReport.Recommendation.SKIP)
    left = get_profile(user).trial_runs_left
    signed_in.post(f"/jobs/{user_job.job_id}/delete", headers={"HX-Request": "true"})
    assert not Job.objects.filter(pk=user_job.job_id).exists()
    assert get_profile(user).trial_runs_left == left


@respx.mock
def test_if_storage_refuses_the_job_stays(signed_in: Client, user: User, storage: Any) -> None:
    version = everything(user)
    respx.delete(f"{BUCKET}/{version.pdf_path}").respond(403)
    response = signed_in.post(f"/jobs/{version.job_id}/delete", headers={"HX-Request": "true"})
    assert escape(JobDeleteFailed.message) in response.content.decode()
    assert ResumeVersion.objects.filter(pk=version.pk).exists()


def test_nobody_can_delete_someone_elses_job(signed_in: Client, other: User) -> None:
    theirs = add(other)
    assert signed_in.post(f"/jobs/{theirs.job_id}/delete").status_code == 404
    assert signed_in.get(f"/jobs/{theirs.job_id}/delete").status_code == 405
    assert Job.objects.filter(pk=theirs.job_id).exists()


def test_the_list_and_the_page_offer_delete(signed_in: Client, user: User) -> None:
    user_job = add(user)
    url = f"/jobs/{user_job.job_id}/delete"
    assert f'hx-post="{url}"' in signed_in.get("/jobs/").content.decode()
    assert f'hx-post="{url}"' in signed_in.get(f"/jobs/{user_job.job_id}").content.decode()
