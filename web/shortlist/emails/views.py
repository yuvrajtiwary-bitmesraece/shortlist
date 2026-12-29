# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Work emails on the job page (spec 3.10, delta 2026-12-08): "Find work emails" on the
referrers card and the Email HR card, "Search the web for their email" and "Guess their
address" under one person, the emails to the company's inboxes, "I sent it", and
"It bounced" / "It went through". HTMX partials. A lookup updates
both cards: the one it was pressed on, and the other "out of band".

Every lookup goes through the user's own `user_jobs` row and contacts, so nobody can
see or change someone else's by guessing an id. Nothing is sent to anyone: the user
opens the email in Gmail and sends it themselves.
"""

from typing import Any, cast
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from shortlist.accounts.models import User
from shortlist.common import locks
from shortlist.jobs.mine import lock_or_404
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach import personal
from shortlist.profiles.services import get_profile
from shortlist.referrers.views import card_context as referrers_context
from shortlist.referrers.views import page_of
from shortlist.tracker import services as tracker
from shortlist.tracker.models import Application, ApplicationEvent
from shortlist.tracker.views import with_card

from . import cards, drafts, services
from .models import EmailContact

DRAFTS_FAILED = "We couldn't write the emails just now. Try again in a minute."
SENT_TRACKED = "Marked sent. It's in your tracker, and a follow-up comes if they don't reply."
SENT_CLOSED = "Marked sent. It's in your tracker."
SENT_LATER = "Marked sent. When you press “I applied”, it goes into your tracker."


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _job(request: HttpRequest, job_id: UUID) -> Job:
    return get_object_or_404(
        UserJob.objects.select_related("job"), user=_user(request), job_id=job_id
    ).job


def hr_context(
    user: User, job: Job, *, message: str = "", error: str = "", auto: bool = True
) -> dict[str, Any]:
    """The Email HR card, as `hr` in the template (the job page has other cards)."""
    contacts = services.hr(user, job)
    emails = personal.email_drafts(user, job, [c.id for c in contacts])
    current = personal.basis(user, job, get_profile(user)) if contacts else ""
    return {
        "job": job,
        "company": job.display_company,
        "lookup": cards.for_inboxes(user, job, bool(contacts)),
        "boxes": [cards.box(c, emails.get(c.id)) for c in contacts],
        "needs_drafts": auto and bool(drafts.todo(contacts, emails, current)),
        "message": message,
        "error": error,
    }


def _hr_card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    context = {"hr": hr_context(_user(request), job, **kwargs), "job": job}
    return render(request, "emails/_hr_card.html", context)


def _referrers_card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    context = referrers_context(_user(request), job, page=page_of(request), **kwargs)
    return render(request, "referrers/_card.html", context)


def _both(request: HttpRequest, job: Job, main: str, **kwargs: Any) -> HttpResponse:
    """The card the button was on (`main`: "referrers" or "emails"), with the message,
    and the other card swapped in out of band, so both show the new addresses."""
    user = _user(request)
    refs = render_to_string(
        "referrers/_card.html",
        referrers_context(
            user, job, page=page_of(request), **(kwargs if main == "referrers" else {})
        ),
        request,
    )
    hr = render_to_string(
        "emails/_hr_card.html",
        {"hr": hr_context(user, job, **(kwargs if main == "emails" else {})), "job": job},
        request,
    )
    first, other, other_id = (
        (refs, hr, "emails") if main == "referrers" else (hr, refs, "referrers")
    )
    return HttpResponse(f'{first}<div id="{other_id}" hx-swap-oob="innerHTML">{other}</div>')


@login_required
@require_GET
def hr_card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    return _hr_card(request, _job(request, job_id))


@login_required
@require_POST
def find_hr(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """ "Find HR emails" on the Email HR card. The emails to the inboxes are written by
    the card's next request, so neither request runs long."""
    job = _job(request, job_id)
    result = services.find(_user(request), job)
    return _both(request, job, "emails", message=result.message, error=result.error)


@login_required
@require_POST
def find_for_people(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """ "Find work emails" on the referrers card."""
    job = _job(request, job_id)
    result = services.find(_user(request), job)
    return _both(request, job, "referrers", message=result.message, error=result.error)


@login_required
@require_POST
def find_for_person(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    """ "Search the web for their email" under one person on the referrers card. Only
    people on this user's own card for this job can be searched for."""
    job = _job(request, job_id)
    result = services.find_person(_user(request), job, candidate_id)
    return _both(request, job, "referrers", message=result.message, error=result.error)


@login_required
@require_POST
def write_drafts(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Write missing or out-of-date emails to the HR people. Never triggers itself
    again, so a failure can't loop."""
    user = _user(request)
    job = _job(request, job_id)
    contacts = services.hr(user, job)
    current = personal.basis(user, job, get_profile(user))
    emails = personal.email_drafts(user, job, [c.id for c in contacts])
    todo = drafts.todo(contacts, emails, current)
    ok = drafts.write(user, job, todo, current) if todo else True
    return _hr_card(request, job, error="" if ok else DRAFTS_FAILED, auto=False)


@login_required
@require_POST
def mark_sent(request: HttpRequest, job_id: UUID, contact_id: UUID) -> HttpResponse:
    """ "I sent it" (or "Undo") on an email: the tracker's email channel, and who gets a
    follow-up (spec flow 7, 3.11)."""
    user = _user(request)
    job = _job(request, job_id)
    contact = get_object_or_404(EmailContact, pk=contact_id, user=user, job=job)
    sent = request.POST.get("sent") != "0"
    now = timezone.now()
    message = ""
    event, data = ApplicationEvent.Type.EMAIL_SENT, {"contact_id": str(contact.id)}
    with transaction.atomic():
        lock_or_404(user.pk, job.pk)
        locks.reread(contact, "sent_at")
        if sent != (contact.sent_at is not None):  # a double click is one email
            contact.sent_at = now if sent else None
            contact.save(update_fields=["sent_at"])
            if sent:
                channel = Application.Channel.EMAIL
                tracker.record(user, job, channel=channel, event=event, data=data, now=now)
        if not sent:
            tracker.unrecord(user, job, events=[event], data=data)
    if sent:
        application = tracker.for_job(user, job)
        if application is None:
            message = SENT_LATER
        else:  # none after the last one, or once the application is decided
            more = application.next_action not in ("", Application.Action.CLOSE)
            message = SENT_TRACKED if more else SENT_CLOSED
    card = _referrers_card if request.POST.get("card") == "referrers" else _hr_card
    return with_card(request, job, card(request, job, message=message))


@login_required
@require_POST
def guess_for_person(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    """ "Guess their address" (or "Try another guess") under one person on the referrers
    card: the next common form, for the user to test with one email."""
    job = _job(request, job_id)
    result = services.guess(_user(request), job, candidate_id)
    return _referrers_card(request, job, message=result.message, error=result.error)


OUTCOMES = {"bounced": EmailContact.Outcome.BOUNCED, "went": EmailContact.Outcome.WENT, "": ""}


@login_required
@require_POST
def mark_outcome(request: HttpRequest, job_id: UUID, contact_id: UUID) -> HttpResponse:
    """ "It bounced", "It went through" or "Undo" on an address the user sent to."""
    user = _user(request)
    job = _job(request, job_id)
    contact = get_object_or_404(EmailContact, pk=contact_id, user=user, job=job)
    outcome = OUTCOMES.get(request.POST.get("outcome", ""))
    if outcome is None:
        return HttpResponse(status=400)
    result = services.tell(user, job, contact, outcome)
    main = "referrers" if request.POST.get("card") == "referrers" else "emails"
    cards = _both(request, job, main, message=result.message, error=result.error)
    return with_card(request, job, cards)  # its next step says who can still be reached
