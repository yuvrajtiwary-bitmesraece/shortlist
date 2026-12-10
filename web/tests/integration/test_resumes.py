# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The resume review, the resume card, downloads and share links (spec 3.6, 3.7): what
the owner sees, short-lived links only, a revoked link stays dead, and nobody else can
open any of it. Needs Postgres (CI)."""

import uuid
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs import services
from shortlist.jobs.models import UserJob
from shortlist.profiles.models import EvidenceItem
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import Run, RunEvent

from .test_jobs import JOB_TEXT

pytestmark = pytest.mark.django_db

ENDPOINT = "https://projectref.storage.supabase.co/storage/v1/s3"
TOKEN = "Tk9fUkVBTF9UT0tFTl8xMg"  # 22 URL-safe characters
ORIGINAL = "Cut p95 latency of the ledger API from 420 ms to 180 ms"
TAILORED = "Cut ledger API latency from 420 ms to 180 ms"


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.resume@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.resume@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture
def storage(settings: Any) -> Any:
    settings.STORAGE_S3_ENDPOINT = ENDPOINT
    settings.STORAGE_S3_REGION = "ap-south-1"
    settings.STORAGE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.STORAGE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_BUCKET = "pdfs"
    return settings


def _evidence(user: User, text: str) -> EvidenceItem:
    return EvidenceItem.objects.create(
        user=user, source=EvidenceItem.Source.NOTE, source_ref="Experience › Acme", text=text
    )


def _content(cites: list[str]) -> dict[str, Any]:
    return {
        "sections": [
            {
                "kind": "experience",
                "items": [
                    {
                        "entry_id": str(uuid.uuid4()),
                        "org": "Acme Payments",
                        "title": "Backend Intern",
                        "location": "Pune",
                        "start": "Jan 2025",
                        "end": "Jun 2025",
                        "bullets": [
                            {
                                "id": "b1",
                                "text": TAILORED,
                                "evidence_ids": cites,
                                "source_id": cites[0],
                                "original_text": ORIGINAL,
                                "change": "edited",
                                "note": "",
                            }
                        ],
                    }
                ],
            },
            {"kind": "projects", "items": []},
        ],
        "education": [],
        "skills": ["Python", "Django"],
        "achievements": [],
    }


def _resume(
    user: User,
    *,
    run_status: str = Run.Status.AWAITING_INPUT,
    status: str = ResumeVersion.Status.DRAFT,
    question: dict[str, Any] | None = None,
    cites: list[str] | None = None,
) -> tuple[UserJob, Run, ResumeVersion]:
    user_job = services.add_job(user, text=JOB_TEXT)
    run = Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.OWNER, status=run_status, thread_id="t"
    )
    RunEvent.objects.create(
        run=run,
        seq=1,
        type=RunEvent.Type.AWAITING_INPUT,
        step="human_review",
        message="Check each line, then approve your resume.",
        data={
            "kind": "review",
            "step": "human_review",
            "question": "Check each line, then approve your resume.",
            "warnings": {},
            "decisions": {},
            **(question or {}),
        },
    )
    approved = status == ResumeVersion.Status.APPROVED
    version = ResumeVersion.objects.create(
        user=user,
        job=user_job.job,
        run=run,
        status=status,
        content=_content(cites or [str(_evidence(user, ORIGINAL).id)]),
        pdf_path=f"{user.pk}/v/Asha_Verma_Northwind_Labs_Backend_Engineer.pdf" if approved else "",
        pages=1 if approved else None,
        share_token=TOKEN if approved else None,
        approved_at=timezone.now() if approved else None,
    )
    return user_job, run, version


# The review -----------------------------------------------------------------------


def test_review_shows_the_draft_with_only_the_users_evidence(
    signed_in: Client, user: User, other: User
) -> None:
    mine = _evidence(user, "Evidence that is mine")
    theirs = _evidence(other, "Evidence that is Bob's")
    _, run, _ = _resume(user, cites=[str(mine.id), str(theirs.id), "not-a-uuid"])
    response = signed_in.get(reverse("run_review", args=[run.id]))
    assert response.status_code == 200
    body = response.content.decode()
    assert '<del class="diff-del">p95 latency of the</del>' in body
    assert "Evidence that is mine" in body and "Evidence that is Bob" not in body
    assert 'name="decision-b1" value="original"' in body
    assert 'data-action="approve"' in body
    assert "confirm_unproven" not in body


def test_review_brings_back_warnings_and_the_last_choices(signed_in: Client, user: User) -> None:
    question = {
        "question": "Some of your edits aren't in your sources. Keep them anyway?",
        "warnings": {"b1": ['"Kafka" isn\'t in the evidence it cites.']},
        "decisions": {"b1": {"action": "edit", "text": "Cut latency with Kafka"}},
    }
    _, run, _ = _resume(user, question=question)
    body = signed_in.get(reverse("run_review", args=[run.id])).content.decode()
    assert "Keep them anyway?" in body
    assert 'name="decision-b1" value="edit" checked' in body
    assert "Cut latency with Kafka</textarea>" in body
    assert 'name="confirm_unproven"' in body


@pytest.mark.parametrize("run_status", [Run.Status.COMPLETED, Run.Status.RUNNING])
def test_review_is_closed_once_the_run_moves_on(
    signed_in: Client, user: User, run_status: str
) -> None:
    _, run, _ = _resume(user, run_status=run_status)
    body = signed_in.get(reverse("run_review", args=[run.id])).content.decode()
    assert "nothing to review" in body and "<form" not in body


def test_the_job_page_and_polling_load_the_review(signed_in: Client, user: User) -> None:
    user_job, run, _ = _resume(user)
    review_url = reverse("run_review", args=[run.id])
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert f'hx-get="{review_url}" hx-trigger="load"' in page
    assert 'data-review-url="/runs/00000000-0000-0000-0000-000000000000/review"' in page
    assert f'data-resume-url="{reverse("job_resume", args=[user_job.job_id])}"' in page
    polled = signed_in.get(reverse("run_events", args=[run.id]), {"after": "0"})
    assert f'hx-get="{review_url}"' in polled.content.decode()


# The card, downloads and share links -------------------------------------------------


def test_the_job_page_shows_the_approved_resume(signed_in: Client, user: User) -> None:
    user_job, _, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert "Your tailored resume" in page
    assert "Asha_Verma_Northwind_Labs_Backend_Engineer.pdf" in page
    assert f'href="{reverse("resume_pdf", args=[version.id])}"' in page
    assert f'value="http://testserver/r/{TOKEN}"' in page
    card = signed_in.get(reverse("job_resume", args=[user_job.job_id])).content.decode()
    assert f"/r/{TOKEN}" in card


def test_a_finished_run_ends_with_its_application_ready(signed_in: Client, user: User) -> None:
    user_job, _, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    ready_url = reverse("job_ready", args=[user_job.job_id])
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert f'data-ready-url="{ready_url}"' in page
    for body in (page, signed_in.get(ready_url).content.decode()):
        assert 'class="run-ready' in body
        assert f'href="{reverse("resume_pdf", args=[version.id])}"' in body
        assert f'data-copy="http://testserver/r/{TOKEN}"' in body
        assert 'href="#messages"' in body


def test_ready_is_only_for_the_resume_the_latest_run_made(signed_in: Client, user: User) -> None:
    user_job, _, _ = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    # A later run stopped at a deal-breaker: it made no resume, so nothing is "ready".
    Run.objects.create(
        user=user,
        job=user_job.job,
        billing=Run.Billing.OWNER,
        status=Run.Status.COMPLETED,
        thread_id="t2",
    )
    ready = signed_in.get(reverse("job_ready", args=[user_job.job_id])).content.decode()
    assert ready.strip() == ""
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert 'class="run-ready' not in page
    assert "Your tailored resume" in page  # the earlier resume's card is still there


def test_a_draft_has_no_card(signed_in: Client, user: User) -> None:
    user_job, _, _ = _resume(user)
    card = signed_in.get(reverse("job_resume", args=[user_job.job_id])).content.decode()
    assert card.strip() == ""


def test_the_owner_downloads_through_a_sixty_second_link(
    signed_in: Client, user: User, storage: Any
) -> None:
    _, _, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    response = signed_in.get(reverse("resume_pdf", args=[version.id]))
    assert response.status_code == 302
    location = response["Location"]
    assert location.startswith(f"{ENDPOINT}/pdfs/{version.pdf_path}?")
    assert "X-Amz-Expires=60&" in location and "X-Amz-Signature=" in location
    assert response["Cache-Control"] == "no-store"
    assert response["Referrer-Policy"] == "no-referrer"


def test_download_without_storage_says_so(signed_in: Client, user: User) -> None:
    _, _, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    response = signed_in.get(reverse("resume_pdf", args=[version.id]))
    assert response.status_code == 503
    assert "isn't set up" in response.content.decode()


def test_a_draft_cant_be_downloaded(signed_in: Client, user: User, storage: Any) -> None:
    _, _, version = _resume(user)
    assert signed_in.get(reverse("resume_pdf", args=[version.id])).status_code == 404


def test_a_share_link_works_until_it_is_revoked(client: Client, user: User, storage: Any) -> None:
    user_job, _, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    shared = client.get(f"/r/{TOKEN}")  # no sign-in needed
    assert shared.status_code == 302
    assert shared["Location"].startswith(f"{ENDPOINT}/pdfs/{version.pdf_path}?")
    assert shared["X-Robots-Tag"] == "noindex, nofollow"
    assert shared["Cache-Control"] == "no-store" and shared["Referrer-Policy"] == "no-referrer"

    client.force_login(user)
    assert client.get(reverse("resume_revoke", args=[version.id])).status_code == 405
    revoked = client.post(reverse("resume_revoke", args=[version.id]))
    assert revoked.status_code == 200
    assert "The share link is revoked" in revoked.content.decode()
    version.refresh_from_db()
    assert version.share_enabled is False and version.share_token == TOKEN
    page = client.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert f"/r/{TOKEN}" not in page

    client.logout()
    gone = client.get(f"/r/{TOKEN}")
    assert gone.status_code == 404 and gone["X-Robots-Tag"] == "noindex, nofollow"


def test_unknown_and_draft_share_tokens_are_not_found(client: Client, user: User) -> None:
    _, _, version = _resume(user)
    ResumeVersion.objects.filter(id=version.id).update(share_token=TOKEN)  # still a draft
    assert client.get(f"/r/{TOKEN}").status_code == 404
    assert client.get("/r/" + "x" * 22).status_code == 404


# Access ---------------------------------------------------------------------------


def test_nobody_else_can_open_a_review_a_resume_or_its_links(
    client: Client, user: User, other: User, storage: Any
) -> None:
    user_job, run, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    client.force_login(other)
    assert client.get(reverse("run_review", args=[run.id])).status_code == 404
    assert client.get(reverse("job_resume", args=[user_job.job_id])).status_code == 404
    assert client.get(reverse("job_ready", args=[user_job.job_id])).status_code == 404
    assert client.get(reverse("resume_pdf", args=[version.id])).status_code == 404
    assert client.post(reverse("resume_revoke", args=[version.id])).status_code == 404
    version.refresh_from_db()
    assert version.share_enabled is True


def test_resume_pages_need_sign_in(client: Client, user: User) -> None:
    user_job, run, version = _resume(
        user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED
    )
    for url in (
        reverse("run_review", args=[run.id]),
        reverse("job_resume", args=[user_job.job_id]),
        reverse("job_ready", args=[user_job.job_id]),
        reverse("resume_pdf", args=[version.id]),
    ):
        response = client.get(url)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], url
    assert client.post(reverse("resume_revoke", args=[version.id])).status_code == 302
