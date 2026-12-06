"""Hunter on the job page (spec 3.10): "Find email" on a person, the Email HR card, and
checking an address. HTMX partials.

Every lookup goes through the user's own `user_jobs` row, candidates and contacts, so
nobody can see or spend on someone else's by guessing an id. Nothing is sent to
anyone: the user opens the email in Gmail and sends it themselves.
"""

from typing import Any, cast
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from shortlist.accounts.models import User
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach import personal
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate
from shortlist.referrers.views import card_context as referrers_context

from . import cards, drafts, services
from .models import EmailContact

DRAFTS_FAILED = "We couldn't write the emails just now. Try again in a minute."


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
        "hunter": cards.hunter_context(user, job, anchor="emails"),
        "boxes": [cards.box(c, emails.get(c.id)) for c in contacts],
        "needs_drafts": auto and bool(drafts.todo(contacts, emails, current)),
        "message": message,
        "error": error,
    }


def _hr_card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    context = {"hr": hr_context(_user(request), job, **kwargs), "job": job}
    return render(request, "emails/_hr_card.html", context)


def _referrers_card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    return render(request, "referrers/_card.html", referrers_context(_user(request), job, **kwargs))


@login_required
@require_GET
def hr_card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    return _hr_card(request, _job(request, job_id))


@login_required
@require_POST
def find_hr(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Up to 3 HR people's emails. The emails to them are written by the card's next
    request, so neither request runs long."""
    job = _job(request, job_id)
    result = services.find_hr(_user(request), job)
    return _hr_card(request, job, message=result.message, error=result.error)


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
def find_email(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    """ "Find email" on a person on the referrers card."""
    job = _job(request, job_id)
    candidate = get_object_or_404(ReferrerCandidate, pk=candidate_id, user=_user(request), job=job)
    result = services.find_for_person(_user(request), job, candidate)
    return _referrers_card(request, job, message=result.message, error=result.error)


@login_required
@require_POST
def verify(request: HttpRequest, job_id: UUID, contact_id: UUID) -> HttpResponse:
    """Check an address (half a credit), then show the card it was checked from."""
    job = _job(request, job_id)
    contact = get_object_or_404(EmailContact, pk=contact_id, user=_user(request), job=job)
    result = services.verify(_user(request), job, contact)
    if request.POST.get("card") == "referrers":
        return _referrers_card(request, job, message=result.message, error=result.error)
    return _hr_card(request, job, message=result.message, error=result.error)
