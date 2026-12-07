"""The job page's referrers card and its actions (spec 3.9, and 3.10's "Find email").
HTMX partials.

Every lookup goes through the user's own `user_jobs` row and their own candidates, so
nobody can see or change another user's referrers by guessing an id. Nothing is sent
to anyone: the user opens LinkedIn or Gmail and sends things themselves.
"""

from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.emails import cards as email_cards
from shortlist.emails import services as emails
from shortlist.jobs.models import Job, UserJob
from shortlist.keys.models import ApiCredential
from shortlist.outreach import personal
from shortlist.outreach.models import OutreachDraft
from shortlist.outreach.views import LINKEDIN_NOTE_LIMIT, in_words
from shortlist.profiles.services import get_profile
from shortlist.tracker import services as tracker
from shortlist.tracker.models import Application, ApplicationEvent

from . import links, notes, samples, services
from . import query as q
from .models import ReferrerCandidate
from .ranking import first_name

NOTES_FAILED = "We couldn't write the notes just now. Try again in a minute."
TRACKED_EVENTS: dict[str, str] = {
    ReferrerCandidate.Status.REQUEST_SENT: ApplicationEvent.Type.REFERRAL_REQUESTED,
    ReferrerCandidate.Status.ACCEPTED: ApplicationEvent.Type.REQUEST_ACCEPTED,
}
UNKNOWN_STATUS = "That isn't a status we know."


@dataclass(frozen=True)
class Card:
    person: ReferrerCandidate
    first_name: str
    note: OutreachDraft | None
    referral: OutreachDraft | None
    shortened: str
    email: email_cards.EmailBox | None = None  # once Hunter found their address


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _job(request: HttpRequest, job_id: UUID) -> Job:
    return get_object_or_404(
        UserJob.objects.select_related("job"), user=_user(request), job_id=job_id
    ).job


def _candidate(request: HttpRequest, job: Job, candidate_id: UUID) -> ReferrerCandidate:
    return get_object_or_404(ReferrerCandidate, pk=candidate_id, user=_user(request), job=job)


def key_url(job: Job) -> str:
    back = reverse("job_detail", args=[job.id]) + "#referrers"
    return f"{reverse('key_page', args=['pdl'])}?{urlencode({'next': back})}"


def _costs(user: User, source: str, left: int | None, company: str) -> dict[str, Any]:
    """What a search costs, as the card says it, for whoever runs the searches."""
    company = company or "this company"
    if source == services.EXA:
        today = services.exa_left_today(user)
        daily = ratelimit.EXA_PEOPLE.max_hits
        free = "1 of your free searches today" if today is not None else "a free search"
        return {
            "can_find": today is None or today > 0,
            "cost_line": "Free."
            if today is None
            else f"Free: {today} of {daily} searches left today.",
            "refresh_line": "Free" if today is None else f"Free · {today} left today",
            "refresh_confirm": f"Find new people at {company}? This uses {free}. People "
            "you've marked as request sent or accepted stay on the list.",
            "replace_label": "Replace",
            "replace_confirm": f"Find someone else at {company}? This uses {free}.",
        }
    return {
        "can_find": bool(left),
        "cost_line": f"Uses up to {q.SLOTS} credits. You have {left} left this month.",
        "refresh_line": f"Up to {q.SLOTS} credits · {left} left this month",
        "refresh_confirm": f"Find {q.SLOTS} new people at {company}? This uses up to "
        f"{q.SLOTS} credits. You have {left} left this month. People you've marked as "
        "request sent or accepted stay on the list.",
        "replace_label": "Replace (1 credit)",
        "replace_confirm": f"Find someone else at {company}? This uses 1 credit. You have "
        f"{left} left this month.",
    }


def card_context(
    user: User, job: Job, *, message: str = "", error: str = "", auto_notes: bool = True
) -> dict[str, Any]:
    now = timezone.now()
    cred = services.credential(user)
    has_key = services.usable(cred)
    source = services.source(user)
    left = services.credits_left(cred, now) if cred is not None else None
    people = services.visible(user, job)
    profile = get_profile(user)
    current = notes.basis(user, job, profile) if people else ""
    found = notes.drafts_for(user, job, [p.id for p in people])
    contacts = emails.for_people(user, job, [p.id for p in people])
    sent_to = personal.email_drafts(user, job, [c.id for c in contacts.values()])
    cards = []
    for person in people:
        mine = found.get(person.id, {})
        note = mine.get(OutreachDraft.Kind.CONNECTION_NOTE)
        contact = contacts.get(person.id)
        cards.append(
            Card(
                person=person,
                first_name=first_name(person.full_name),
                note=note,
                referral=mine.get(OutreachDraft.Kind.REFERRAL_REQUEST),
                shortened=in_words(list((note.meta or {}).get("shortened") or [])) if note else "",
                email=email_cards.box(contact, sent_to.get(contact.id)) if contact else None,
            )
        )
    company = job.display_company
    return {
        "job": job,
        "company": company,
        "has_key": has_key,
        "source": source,
        **_costs(user, source, left, company),
        "key_invalid": cred is not None and cred.status == ApiCredential.Status.INVALID,
        "credits_left": left,
        "max_credits": q.SLOTS,
        "searched": services.latest_find(user, job) is not None,
        "cards": [c for c in cards if c.person.status != ReferrerCandidate.Status.LEFT],
        "left_cards": [c for c in cards if c.person.status == ReferrerCandidate.Status.LEFT],
        "needs_notes": auto_notes and bool(notes.todo(people, found, current, contacts, sent_to)),
        "free_links": links.free_links(
            company=company,
            role=services.job_role(job),
            city=services.job_city(job),
            school_linkedin_url=profile.college_linkedin_url,
        ),
        "samples": samples.PEOPLE if not source else (),
        "sample_company": samples.COMPANY,
        "key_url": key_url(job),
        "message": message,
        "error": error,
        "linkedin_note_limit": LINKEDIN_NOTE_LIMIT,
        "hunter": email_cards.hunter_context(user, job, anchor="referrers"),
    }


def _card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    return render(request, "referrers/_card.html", card_context(_user(request), job, **kwargs))


@login_required
@require_GET
def card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    return _card(request, _job(request, job_id))


@login_required
@require_POST
def find(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Find people (or, with a search already done, 5 new ones: "Refresh"). The notes
    are written by the card's next request, so neither request runs long."""
    job = _job(request, job_id)
    result = services.find(_user(request), job)
    return _card(request, job, message=result.message, error=result.error)


@login_required
@require_POST
def replace(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    job = _job(request, job_id)
    result = services.replace(_user(request), job, _candidate(request, job, candidate_id))
    return _card(request, job, message=result.message, error=result.error)


@login_required
@require_POST
def status(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    job = _job(request, job_id)
    candidate = _candidate(request, job, candidate_id)
    new = request.POST.get("status", "")
    if not services.set_status(candidate, new):
        return _card(request, job, error=UNKNOWN_STATUS)
    event = TRACKED_EVENTS.get(new)
    if event:  # the tracker's referral channel (spec 3.11)
        tracker.record(
            _user(request),
            job,
            channel=Application.Channel.REFERRAL,
            event=event,
            data={"candidate_id": str(candidate.id)},
        )
    return _card(request, job)


@login_required
@require_POST
def write_notes(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Write missing or out-of-date messages for everyone on the card (notes, and emails
    for people whose address Hunter found). Never triggers itself again, so a failure
    can't loop."""
    user = _user(request)
    job = _job(request, job_id)
    people = services.visible(user, job)
    current = notes.basis(user, job, get_profile(user))
    contacts = emails.for_people(user, job, [p.id for p in people])
    todo = notes.todo(
        people,
        notes.drafts_for(user, job, [p.id for p in people]),
        current,
        contacts,
        personal.email_drafts(user, job, [c.id for c in contacts.values()]),
    )
    ok = notes.write(user, job, todo, current) if todo else True
    return _card(request, job, error="" if ok else NOTES_FAILED, auto_notes=False)
