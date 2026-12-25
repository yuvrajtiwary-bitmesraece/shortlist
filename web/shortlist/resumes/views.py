# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The resume review, the resume card, downloads and share links (spec 3.6, 3.7).

PDFs live in a private bucket. Nobody gets a lasting link to one: the owner's download
and the public share link both answer with a redirect to a link that works for 60
seconds, made after checking who is asking (the owner) or that the share link is still
on. The share token is 128 random bits; a revoked or unknown one is a plain 404.
"""

import logging
import re
from typing import cast
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from shortlist.accounts.models import User
from shortlist.common import request_cache
from shortlist.jobs.models import UserJob
from shortlist.profiles.models import EvidenceItem
from shortlist.profiles.services import owner_contact
from shortlist.runs.models import Run, RunEvent

from . import review as review_view
from .models import ResumeVersion
from .storage import StorageNotConfigured, download_url

logger = logging.getLogger(__name__)

SHARE_TOKEN = re.compile(r"[A-Za-z0-9_-]{22}")
NOT_CONFIGURED = "PDF storage isn't set up yet, so the PDF can't be opened."


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _no_store(response: HttpResponse) -> HttpResponse:
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"  # the signed link never leaks onward
    return response


def _redirect_to_pdf(version: ResumeVersion) -> HttpResponse:
    try:
        url = download_url(version.pdf_path)
    except StorageNotConfigured:
        return _no_store(HttpResponse(NOT_CONFIGURED, status=503, content_type="text/plain"))
    return _no_store(HttpResponseRedirect(url))


@login_required
@require_GET
def review(request: HttpRequest, run_id: UUID) -> HttpResponse:
    """HTMX partial: the draft to review, while the run waits for it."""
    run = get_object_or_404(Run, id=run_id, user=_user(request))
    asked = run.events.filter(type=RunEvent.Type.AWAITING_INPUT).order_by("-seq").first()
    question = asked.data if asked else {}
    version = (
        ResumeVersion.objects.filter(run=run, status=ResumeVersion.Status.DRAFT).first()
        if run.status == Run.Status.AWAITING_INPUT and question.get("kind") == "review"
        else None
    )
    if version is None:
        return render(request, "resumes/_review.html", {"closed": True})
    content = version.content or {}
    wanted = review_view.evidence_ids(content)
    valid = []
    for value in wanted:
        try:
            valid.append(UUID(value))
        except ValueError:
            continue
    evidence = {
        str(e.id): e for e in EvidenceItem.objects.filter(user=_user(request), id__in=valid)
    }
    warnings = question.get("warnings") or {}
    decisions = question.get("decisions") or {}
    sections = review_view.build(content, evidence, warnings, decisions)
    context = {
        "closed": False,
        "run": run,
        "question": question,
        "sections": sections,
        "reworded": review_view.reworded(sections),
        "skills": content.get("skills") or [],
        "warnings": warnings,
        "contact": owner_contact(_user(request), run.created_at),
    }
    return render(request, "resumes/_review.html", context)


def card_context(request: HttpRequest, version: ResumeVersion | None) -> dict[str, object]:
    share_url = ""
    if version is not None and version.share_enabled and version.share_token:
        share_url = request.build_absolute_uri(reverse("shared_resume", args=[version.share_token]))
    return {"resume": version, "share_url": share_url}


def latest_approved(user: User, job_id: UUID) -> ResumeVersion | None:
    """Read once per request (common/request_cache): the job page's resume, messages,
    people and HR cards each need it. Web never approves a version (the AI service
    does), so it can't change during a web request."""

    def read() -> ResumeVersion | None:
        return (
            ResumeVersion.objects.filter(
                user=user, job_id=job_id, status=ResumeVersion.Status.APPROVED
            )
            .order_by("-approved_at", "-created_at")
            # The cards need its links and run, never the resume itself or its checks
            # (tens of KB of JSON, read by every card of the job page).
            .defer("content", "verification", "critic")
            .first()
        )

    return request_cache.get_or_make(("approved", user.pk, job_id), read)


@login_required
@require_GET
def card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """HTMX partial: the latest approved resume for this job, with its links."""
    user_job = get_object_or_404(UserJob, user=_user(request), job_id=job_id)
    version = latest_approved(_user(request), user_job.job_id)
    return render(request, "resumes/_card.html", card_context(request, version))


@login_required
@require_GET
def ready(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """HTMX partial: "Your application is ready" under a finished run, with the PDF and
    its share link. Only for the resume the latest run made: a run stopped at a
    deal-breaker made none, and an older resume isn't what it just prepared."""
    user = _user(request)
    user_job = get_object_or_404(UserJob, user=user, job_id=job_id)
    version = latest_approved(user, user_job.job_id)
    latest = Run.objects.filter(user=user, job_id=user_job.job_id).order_by("-created_at").first()
    if version is not None and (latest is None or version.run_id != latest.id):
        version = None
    return render(request, "resumes/_ready.html", card_context(request, version))


@login_required
@require_GET
def download(request: HttpRequest, version_id: UUID) -> HttpResponse:
    version = get_object_or_404(
        ResumeVersion, id=version_id, user=_user(request), status=ResumeVersion.Status.APPROVED
    )
    return _redirect_to_pdf(version)


@login_required
@require_POST
def revoke(request: HttpRequest, version_id: UUID) -> HttpResponse:
    """Revoke the share link for good (a new run makes a new one)."""
    version = get_object_or_404(
        ResumeVersion, id=version_id, user=_user(request), status=ResumeVersion.Status.APPROVED
    )
    ResumeVersion.objects.filter(id=version.id).update(share_enabled=False)
    version.share_enabled = False
    response = render(request, "resumes/_card.html", card_context(request, version))
    # The messages and the "ready" strip have the link too: run.js loads them again.
    response["HX-Trigger"] = "share-revoked"
    return response


def _not_found(request: HttpRequest) -> HttpResponse:
    return HttpResponseNotFound(render_to_string("404.html", request=request))


@require_GET
def shared(request: HttpRequest, token: str) -> HttpResponse:
    """The public share link: no sign-in, never indexed, never cached."""
    version = None
    if SHARE_TOKEN.fullmatch(token):
        version = ResumeVersion.objects.filter(
            share_token=token, share_enabled=True, status=ResumeVersion.Status.APPROVED
        ).first()
    response = _not_found(request) if version is None else _redirect_to_pdf(version)
    response["X-Robots-Tag"] = "noindex, nofollow"
    return _no_store(response)
