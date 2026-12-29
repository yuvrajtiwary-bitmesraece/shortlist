# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The tracker's pages (spec 3.11, 3.16): "I applied" on the job page, /applications,
/applications/<id>, the one-tap check, notifications and /stats.

Every lookup goes through the signed-in user's own rows, so guessing an id shows
nothing. Nothing is sent from here: follow-ups are drafts the user sends themselves.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from shortlist.accounts.models import User
from shortlist.common import locks
from shortlist.common.paging import number_of, page_of
from shortlist.emails.models import EmailContact
from shortlist.jobs import prep
from shortlist.jobs.mine import lock_or_404
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach import gmail, revoked
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate
from shortlist.resumes.views import latest_approved

from . import followups, notify, plan, services, stats
from .models import Application, ApplicationEvent

NOTIFICATIONS_SHOWN = 50
APPLICATIONS_A_PAGE = 100
NEXT_STEP: dict[str, str] = {
    Application.Action.CHECK: "we'll ask whether {company} replied",
    Application.Action.FOLLOWUP1: "your first follow-up will be ready",
    Application.Action.FOLLOWUP2: "your last follow-up will be ready",
    Application.Action.CLOSE: "if there's no reply, it's marked “No response”",
}
FOLLOWUPS = (Application.Action.FOLLOWUP1, Application.Action.FOLLOWUP2)
STATUS_PILL: dict[str, str] = {
    Application.Status.APPLIED: "pill-info",
    Application.Status.REPLIED: "pill-proven",
    Application.Status.INTERVIEW: "pill-proven",
    Application.Status.OFFER: "pill-proven",
    Application.Status.REJECTED: "pill-block",
    Application.Status.NO_RESPONSE: "pill-warn",
    Application.Status.WITHDRAWN: "pill-warn",
}


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _job(request: HttpRequest, job_id: UUID) -> Job:
    return get_object_or_404(
        UserJob.objects.select_related("job"), user=_user(request), job_id=job_id
    ).job


def _application(request: HttpRequest, application_id: UUID) -> Application:
    found = services.mine(_user(request), application_id)
    if found is None:
        raise Http404
    return found


def next_step(
    application: Application,
    days: dict[str, int],
    now: datetime | None = None,
    *,
    people: dict[UUID, list[followups.Target]] | None = None,
) -> str:
    """What happens next and when; `days` is the user's follow-up plan, and `people` who
    their follow-ups go to, if a list already looked. A step already due waits for the
    next daily pass (one whose follow-up couldn't be written is tried again then), so it
    doesn't name a day that has passed."""
    if not application.is_open or not application.next_action:
        return ""
    action, at = application.next_action, application.next_action_at
    if action in FOLLOWUPS:
        found = followups.targets(application) if people is None else people[application.id]
        if not found:  # nobody to write to: those days pass quietly, up to the close
            action, at = Application.Action.CLOSE, plan.due(application.applied_at, days["close"])
    text = NEXT_STEP.get(action, "")
    if not text:
        return ""
    company = application.job.display_company or "the company"
    due = at is not None and at <= (now or timezone.now())
    return f"{'Within a day' if due else day_label(at)}, {text.format(company=company)}."


def day_label(moment: datetime | None) -> str:
    """ "On Fri 12 Dec" (IST)."""
    if moment is None:
        return ""
    local = moment.astimezone(plan.IST)
    return f"On {local:%a} {local.day} {local:%b}"


# --- The job page card ---


def card_context(user: User, job: Job, *, message: str = "") -> dict[str, Any]:
    """The job page's "Track it" card, as `track` (the job page has other cards)."""
    application = services.for_job(user, job)
    chosen = application.channels if application else services.suggested_channels(user, job)
    labels = dict(Application.Channel.choices)
    days = plan.days_of(get_profile(user).followup_days)
    return {
        "application": application,
        "channels": [
            {"value": value, "label": label, "checked": value in chosen}
            for value, label in Application.Channel.choices
        ],
        "used": [labels[c] for c in application.channels if c in labels] if application else [],
        "next_step": next_step(application, days) if application else "",
        "pill": STATUS_PILL.get(application.status, "pill-info") if application else "",
        "days": days,
        "message": message,
    }


def _card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    context = {"job": job, "track": card_context(_user(request), job, **kwargs)}
    return render(request, "tracker/_card.html", context)


def with_card(request: HttpRequest, job: Job, response: HttpResponse) -> HttpResponse:
    """`response`, a card where something was marked sent (or undone), plus the "Track it"
    card out of band. It ticks what the user did, and it was only drawn with the page: "I
    applied" pressed in the same visit saved "Applied on their site" alone, so nobody they
    had written to got a follow-up (2026-12-29)."""
    card = _card(request, job).content.decode()
    response.write(f'<div id="tracker" hx-swap-oob="innerHTML">{card}</div>')
    return response


@login_required
@require_GET
def job_card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    return _card(request, _job(request, job_id))


@login_required
@require_POST
def apply(request: HttpRequest, job_id: UUID) -> HttpResponse:
    user, job = _user(request), _job(request, job_id)
    try:
        application, created = services.apply(
            user, job, request.POST.getlist("channels"), resume=latest_approved(user, job.id)
        )
    except UserJob.DoesNotExist:
        raise Http404 from None
    message = ""
    if created:
        company = job.display_company or "the company"
        message = (
            f"Tracked. {day_label(application.next_action_at)} we'll ask whether {company} replied."
        )
    return _card(request, job, message=message)


# --- /applications ---


@login_required
@require_GET
def applications(request: HttpRequest) -> HttpResponse:
    found = (
        Application.objects.filter(user=_user(request))
        .select_related("job")
        .defer("job__description", "job__parsed")  # the list shows titles, not posts
        .fetch_mode(models.FETCH_PEERS)  # Django 6.1: no per-row lazy loads
        .order_by("-applied_at", "-id")
    )
    page = page_of(found, number_of(request), APPLICATIONS_A_PAGE)
    days = plan.days_of(get_profile(_user(request)).followup_days)
    people = followups.targets_of([a for a in page.rows if a.next_action in FOLLOWUPS])
    items = [
        {
            "application": a,
            "next_step": next_step(a, days, people=people),
            "pill": STATUS_PILL.get(a.status, ""),
        }
        for a in page.rows
    ]
    return render(request, "tracker/applications.html", {"items": items, "list": page})


@dataclass(frozen=True)
class FollowupBox:
    draft: OutreachDraft
    email: bool
    to: str  # the address, for an email to a work address we found
    name: str
    linkedin_url: str
    gmail_url: str
    gmail_cut: bool
    mailto_url: str
    sent: bool
    words: int


def followup_boxes(application: Application) -> list[FollowupBox]:
    drafts = followups.drafts_for(application)
    if drafts:
        revoked.clean(drafts, revoked.tokens(application.user, application.job_id))
    contact_ids = [d.meta.get("contact_id") for d in drafts if (d.meta or {}).get("contact_id")]
    contacts = {
        str(c.id): c
        for c in EmailContact.objects.filter(user_id=application.user_id, id__in=contact_ids)
    }
    people = {
        p.id: p
        for p in ReferrerCandidate.objects.filter(
            user_id=application.user_id,
            id__in=[d.candidate_id for d in drafts if d.candidate_id],
        )
    }
    out = []
    for d in drafts:
        meta = d.meta or {}
        contact = contacts.get(str(meta.get("contact_id") or ""))
        person = people.get(d.candidate_id) if d.candidate_id else None
        email = d.kind == OutreachDraft.Kind.FOLLOWUP_EMAIL
        to = contact.email if contact else ""
        url, cut = gmail.fit_gmail(to, d.subject, d.body) if email else ("", False)
        name = (contact.full_name if contact else person.full_name if person else "") or ""
        out.append(
            FollowupBox(
                draft=d,
                email=email,
                to=to,
                name=name,
                linkedin_url=person.linkedin_url if person else "",
                gmail_url=url,
                gmail_cut=cut,
                mailto_url=gmail.mailto_url(to, d.subject, d.body) if email else "",
                sent=bool(meta.get("sent_at")),
                words=len(d.body.split()),
            )
        )
    return out


def _detail_context(application: Application) -> dict[str, Any]:
    events = services.timeline(application)
    days = plan.days_of(get_profile(application.user).followup_days)
    return {
        "application": application,
        "job": application.job,
        "pill": STATUS_PILL.get(application.status, "pill-info"),
        "next_step": next_step(application, days),
        "events": events,
        "channels": [
            {"value": v, "label": label, "checked": v in application.channels}
            for v, label in Application.Channel.choices
        ],
        "statuses": [
            (v, label)
            for v, label in Application.Status.choices
            if v in services.SETTABLE and v != application.status
        ],
        "boxes": followup_boxes(application),
        "pending": services.pending_requests(application)
        if application.status == Application.Status.NO_RESPONSE
        else [],
        "days": days,
        "day_number": plan.day_number(application.applied_at, timezone.now()),
        "event_labels": dict(ApplicationEvent.Type.choices),
        **prep.context(
            application.job,
            application.user_id,
            interview=application.status == Application.Status.INTERVIEW,
        ),
    }


@login_required
@require_GET
def application(request: HttpRequest, application_id: UUID) -> HttpResponse:
    found = _application(request, application_id)
    return render(request, "tracker/application.html", _detail_context(found))


@login_required
@require_POST
def update(request: HttpRequest, application_id: UUID) -> HttpResponse:
    found = _application(request, application_id)
    services.set_channels(found, request.POST.getlist("channels"))
    services.set_notes(found, request.POST.get("notes", ""))
    messages.success(request, "Saved.")
    return redirect("application", application_id=found.id)


@login_required
@require_POST
def set_status(request: HttpRequest, application_id: UUID) -> HttpResponse:
    found = _application(request, application_id)
    status = request.POST.get("status", "")
    if not services.set_status(found, status):
        messages.error(request, "That isn't a status we know.")
    else:
        messages.success(request, f"Marked “{Application.Status(status).label}”.")
    return redirect("application", application_id=found.id)


@login_required
@require_POST
def followup_sent(request: HttpRequest, application_id: UUID, draft_id: UUID) -> HttpResponse:
    found = _application(request, application_id)
    draft = get_object_or_404(
        OutreachDraft,
        pk=draft_id,
        user=_user(request),
        job_id=found.job_id,
        kind__in=followups.KINDS,
    )
    with transaction.atomic():
        lock_or_404(found.user_id, found.job_id)
        locks.reread(draft, "meta")
        meta = dict(draft.meta or {})
        if not meta.get("sent_at"):
            now = timezone.now()
            meta["sent_at"] = now.isoformat()
            draft.meta = meta
            draft.save(update_fields=["meta", "updated_at"])
            email = draft.kind == OutreachDraft.Kind.FOLLOWUP_EMAIL
            ApplicationEvent.objects.create(
                application=found,
                type=ApplicationEvent.Type.FOLLOWUP_SENT,
                channel=Application.Channel.EMAIL if email else Application.Channel.REFERRAL,
                data={"draft_id": str(draft.id), "round": meta.get("round")},
                created_at=now,
            )
            messages.success(request, "Marked sent.")
    return redirect(f"/applications/{found.id}#followups")


# --- The one-tap check ---


@login_required
@require_http_methods(["GET", "POST"])
def check(request: HttpRequest, application_id: UUID) -> HttpResponse:
    found = _application(request, application_id)
    answered = ""
    if request.method == "POST":
        answer = request.POST.get("answer", "")
        if services.answer_check(found, answer):
            answered = answer
    context = {
        "application": found,
        "job": found.job,
        "answered": answered,
        "next_step": next_step(found, plan.days_of(get_profile(found.user).followup_days)),
        "answers": services.ANSWERS,
    }
    return render(request, "tracker/check.html", context)


# --- Notifications and stats ---


@login_required
@require_GET
def notifications(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    items = list(user.notifications.order_by("-created_at")[:NOTIFICATIONS_SHOWN])
    unread = {n.id for n in items if n.read_at is None}
    notify.mark_read(user)
    return render(request, "tracker/notifications.html", {"items": items, "unread": unread})


@login_required
@require_GET
def stats_page(request: HttpRequest) -> HttpResponse:
    return render(request, "tracker/stats.html", {"stats": stats.compute(_user(request))})
