# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Job pages (spec 3.16): inbox, add a job, the job page and its HTMX partials.

Every lookup goes through the user's own `user_jobs` row, so one user can never open
another user's job, run or fit report by guessing an id.
"""

from typing import Any, cast
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import OuterRef, Subquery
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.http import urlencode
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django_htmx.http import HttpResponseClientRedirect

from shortlist.accounts.models import User
from shortlist.common.paging import number_of, page_of
from shortlist.emails.views import hr_context
from shortlist.integrations.earlybird import linking
from shortlist.outreach import brief
from shortlist.outreach.views import messages_context
from shortlist.privacy import services as privacy
from shortlist.profiles.models import EvidenceItem
from shortlist.profiles.services import current_upload, get_profile, owner_contact
from shortlist.referrers.views import card_context as referrers_card_context
from shortlist.resumes.views import card_context as resume_card_context
from shortlist.resumes.views import latest_approved
from shortlist.runs import trials
from shortlist.runs.models import FitReport, Run
from shortlist.tracker import todo
from shortlist.tracker.views import card_context as tracker_card_context

from . import prep, services
from .forms import JobForm
from .models import Job, UserJob

JOBS_A_PAGE = 50
STATUS_LABELS = {"proven": "Proven", "partial": "Partly", "missing": "Missing"}
LEVELS = {
    "intern": "Intern",
    "new_grad": "New grad",
    "junior": "Junior",
    "mid": "Mid-level",
    "senior": "Senior",
    "staff_plus": "Staff or above",
}
RECOMMENDATIONS = {
    "apply": "Apply",
    "stretch": "A stretch: apply if you're keen",
    "skip": "Probably skip this one",
}


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _user_job(request: HttpRequest, job_id: UUID) -> UserJob:
    return get_object_or_404(
        UserJob.objects.select_related("job"), user=_user(request), job_id=job_id
    )


@login_required
@require_GET
def inbox(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    latest_score = (
        FitReport.objects.filter(run__user=user, run__job=OuterRef("job"))
        .order_by("-run__created_at")
        .values("score")[:1]
    )
    latest_status = (
        Run.objects.filter(user=user, job=OuterRef("job"), kind=Run.Kind.APPLICATION)
        .order_by("-created_at")
        .values("status")[:1]
    )
    items = (
        UserJob.objects.filter(user=user)
        .select_related("job")
        # The list shows a title and company, never the post (up to 12 KB) or what the
        # parser read from it: those load only for a row that has no title or company
        # column yet, once for all of them (delta 2026-12-09).
        .defer("job__description", "job__parsed")
        # Django 6.1: anything not selected above loads for every row in one query.
        .fetch_mode(models.FETCH_PEERS)
        .annotate(fit_score=Subquery(latest_score), run_status=Subquery(latest_status))
        .order_by("-created_at", "-id")
    )
    waiting, total = todo.for_user(user, timezone.now())
    context = {
        "list": page_of(items, number_of(request), JOBS_A_PAGE),
        "earlybird_available": linking.available(),
        "todo": waiting,
        "todo_total": total,
    }
    return render(request, "jobs/inbox.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def new(request: HttpRequest) -> HttpResponse:
    form = JobForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user_job = services.add_job(
                _user(request), text=form.cleaned_data["text"], url=form.cleaned_data["url"]
            )
        except services.JobInputError as exc:
            form.add_error(None, exc.message)
        else:
            url = reverse("job_detail", args=[user_job.job_id])
            if getattr(request, "htmx", False):
                return HttpResponseClientRedirect(url)
            return redirect(url)
    template = "jobs/_new_form.html" if getattr(request, "htmx", False) else "jobs/new.html"
    # 422, which HTMX is set to draw (base.html): with 400 it drew nothing, so a link that
    # couldn't be read looked like no answer at all (delta 2026-12-08).
    return render(request, template, {"form": form}, status=422 if form.errors else 200)


def _access_context(user: User, job_id: UUID) -> dict[str, Any]:
    """Whether a check can start, and the way to a key, for the job's page."""
    back = urlencode({"next": reverse("job_detail", args=[job_id])})
    return {
        "access": trials.access(user, timezone.now()),
        "gemini_key_url": f"{reverse('key_page', args=['gemini'])}?{back}",
    }


def _resume_changed(user: User, run: Run | None) -> bool:
    """The user saved their resume again while this check waits for them, or after it
    stopped: what it goes on with was written from the old lines."""
    if run is None or run.status not in (Run.Status.AWAITING_INPUT, Run.Status.FAILED):
        return False
    upload = current_upload(user)
    saved = upload.confirmed_at if upload else None
    return saved is not None and saved > run.created_at


@login_required
@require_GET
def detail(request: HttpRequest, job_id: UUID) -> HttpResponse:
    user_job = _user_job(request, job_id)
    user = _user(request)
    run = (
        Run.objects.filter(user=user, job_id=job_id)
        .select_related("fit_report")
        .order_by("-created_at")
        .first()
    )
    events = list(run.events.order_by("seq")) if run else []
    question = None
    if run and run.status == Run.Status.AWAITING_INPUT:
        asked = [e for e in events if e.type == "awaiting_input"]
        question = asked[-1].data if asked else None
    track = tracker_card_context(user, user_job.job)
    interview = bool(track["application"]) and track["application"].status == "interview"
    reported = run if run and hasattr(run, "fit_report") else None
    if run and run.is_finished and reported is None:
        # It stopped before its own report: the last one stands, as `fit` shows it.
        reported = _last_reported(user, user_job.job)
    has_report = reported is not None
    context = {
        "user_job": user_job,
        "job": user_job.job,
        "run": run,
        "events": events,
        "last_seq": events[-1].seq if events else 0,
        "question": question,
        "resume_changed": _resume_changed(user, run),
        "has_report": has_report,
        "fit": fit_context(user, reported) if reported else None,
        "profile_ready": EvidenceItem.objects.filter(user=user, archived_at__isnull=True).exists(),
        "ai_url": settings.AI_BASE_URL,
        **_access_context(user, job_id),
        **resume_card_context(request, latest_approved(user, job_id)),
        **messages_context(user, job_id),
        **referrers_card_context(user, user_job.job),
        "hr": hr_context(user, user_job.job),
        "track": track,
        **prep.context(user_job.job, user.pk, interview=interview),
    }
    # The messages a run writes need a brief: fill in the default if it's still empty.
    brief.ensure(user, get_profile(user))
    return render(request, "jobs/detail.html", context)


@login_required
@require_POST
def delete(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Delete a job the user doesn't want, with everything Shortlist made for it (delta
    2026-12-09). From the list, the row goes; from the job's page, back to the list."""
    user_job = _user_job(request, job_id)
    title = user_job.job.display_title
    htmx = getattr(request, "htmx", False)
    try:
        privacy.delete_job(_user(request), user_job, timezone.now())
    except (privacy.JobBusy, privacy.JobDeleteFailed) as exc:
        if not htmx:
            messages.error(request, exc.message)
            return redirect("job_detail", job_id=job_id)
        response = HttpResponse(format_html('<p class="toast-error">{}</p>', exc.message))
        response["HX-Retarget"] = "#demo-notice"  # the floating notice (base.html)
        response["HX-Reswap"] = "innerHTML"
        return response
    if htmx and request.POST.get("from") == "list":
        user = _user(request)
        waiting, total = todo.for_user(user, timezone.now())
        empty = not UserJob.objects.filter(user=user).exists()
        response = render(
            request,
            "jobs/_deleted_from_list.html",
            {
                "empty": empty,
                "earlybird_available": empty and linking.available(),
                "todo": waiting,
                "todo_total": total,
            },
        )
        if empty:
            response["HX-Retarget"] = "#job-list"
            response["HX-Reswap"] = "outerHTML swap:200ms"
        return response
    messages.success(request, f"Deleted “{title}”.")
    if htmx:
        return HttpResponseClientRedirect(reverse("jobs"))
    return redirect("jobs")


@login_required
@require_GET
def details(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """HTMX partial: the parsed job and this user's deal-breakers. When this read the
    job for the first time, the page's title lines come along (out of band) and the
    cards that use the company are told to refresh (HX-Trigger job-changed)."""
    user_job = _user_job(request, job_id)
    job = user_job.job
    unread = job.parsed is None
    try:
        found = services.load_details(_user(request), user_job)
    except services.JobInputError as exc:
        return render(request, "jobs/_details_error.html", {"job": job, "error": exc.message})
    if unread:
        # The AI service saved the parse and filled in the empty title, company and place.
        job.refresh_from_db(fields=["title", "company", "location_raw", "parsed"])
    response = render(
        request,
        "jobs/_details.html",
        {
            "job": job,
            "parsed": found.parsed,
            "knockouts": found.knockouts,
            "level": LEVELS.get(found.parsed.get("seniority", ""), ""),
            "just_read": unread,
        },
    )
    if unread:
        response["HX-Trigger"] = "job-changed"
    return response


def _uuids(values: list[Any]) -> list[UUID]:
    out = []
    for value in values:
        try:
            out.append(UUID(str(value)))
        except ValueError:
            continue
    return out


@login_required
@require_GET
def fit(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """HTMX partial, loaded when a check ends: the latest fit report, each requirement
    with its cited evidence. The free runs left come along out of band."""
    user = _user(request)
    run = _last_reported(user, _user_job(request, job_id).job)
    report = fit_context(user, run) if run else {"report": None}
    parts = [render_to_string("jobs/_fit.html", report, request).strip()]
    access = _access_context(user, job_id)
    for box, template in (("run-access", "_access"), ("run-key", "_access_key")):
        inside = render_to_string(f"runs/{template}.html", access, request).strip()
        parts.append(f'<div id="{box}" hx-swap-oob="innerHTML">{inside}</div>')
    return HttpResponse("".join(parts))


def _last_reported(user: User, job: Job) -> Run | None:
    """The newest check of this job that got as far as its fit report."""
    return (
        Run.objects.filter(user=user, job=job, fit_report__isnull=False)
        .select_related("fit_report")
        .order_by("-created_at")
        .first()
    )


def fit_context(user: User, run: Run) -> dict[str, Any]:
    """The fit report of a run that has one, each requirement with its cited evidence:
    for the partial, and drawn with the job page itself (no second request, and nothing
    below it jumps when it arrives)."""
    report = run.fit_report
    cited = _uuids([i for r in report.requirements for i in r.get("evidence_ids", [])])
    evidence = {str(e.id): e for e in EvidenceItem.objects.filter(user=user, id__in=cited)}
    rows = [
        {
            **r,
            "label": STATUS_LABELS.get(r.get("status", ""), "Missing"),
            "evidence": [evidence[i] for i in r.get("evidence_ids", []) if i in evidence],
        }
        for r in report.requirements
    ]
    return {
        "report": report,
        "recommendation": RECOMMENDATIONS.get(report.recommendation, ""),
        "must": [r for r in rows if r.get("kind") == "must"],
        "nice": [r for r in rows if r.get("kind") == "nice"],
        "knockouts": report.knockouts,
        "contact": owner_contact(user, run.created_at),
    }
