"""The job page's referrers card and its actions (spec 3.9, and 3.10's work emails).
HTMX partials.

Every lookup goes through the user's own `user_jobs` row and their own candidates, so
nobody can see or change another user's referrers by guessing an id. Nothing is sent
to anyone: the user opens LinkedIn or Gmail and sends things themselves.
"""

from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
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
from shortlist.keys import own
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
    email: email_cards.EmailBox | None = None  # once "Find work emails" found one


@dataclass(frozen=True)
class Group:
    label: str
    cards: list[Card]


def groups(cards: list[Card], *, college: str, company: str) -> list[Group]:
    """The page's people under headings, in the card's order inside each."""
    labels = (
        f"From {college}" if college else "From your college",
        "Same role",
        "Recruiters and HR",
        "Founders, leaders and managers",
        f"Others at {company}" if company else "Others",
    )
    by_group: dict[int, list[Card]] = {}
    for card in cards:
        by_group.setdefault(services.group(card.person), []).append(card)
    return [Group(labels[n], by_group[n]) for n in sorted(by_group)]


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _job(request: HttpRequest, job_id: UUID) -> Job:
    return get_object_or_404(
        UserJob.objects.select_related("job"), user=_user(request), job_id=job_id
    ).job


def _candidate(request: HttpRequest, job: Job, candidate_id: UUID) -> ReferrerCandidate:
    return get_object_or_404(ReferrerCandidate, pk=candidate_id, user=_user(request), job=job)


def key_url(job: Job, provider: str = "pdl") -> str:
    back = reverse("job_detail", args=[job.id]) + "#referrers"
    return f"{reverse('key_page', args=[provider])}?{urlencode({'next': back})}"


def _costs(user: User, source: str, left: int | None, company: str) -> dict[str, Any]:
    """What a search costs, as the card says it, for whoever runs the searches."""
    company = company or "this company"
    if source == services.EXA:
        now = timezone.now()
        today = services.exa_left_today(user, now)
        daily = ratelimit.EXA_PEOPLE.max_hits
        month = bool(settings.EXA_API_KEY) and services.exa_budget_left(now)
        free_now = month and (today is None or today > 0)
        mine = own.has_own(user, ApiCredential.Provider.EXA)
        if free_now:
            free = "1 of your free searches today" if today is not None else "a free search"
            cost_line = (
                "Free." if today is None else f"Free: {today} of {daily} searches left today."
            )
            refresh_line = "Free" if today is None else f"Free · {today} left today"
        else:
            free = "your own Exa key" if mine else "a search"
            used = (
                f"You've used today's {daily} free searches"
                if month
                else "Shortlist's free searches are used up for this month"
            )
            cost_line = f"{used}, so searches now use your own Exa key." if mine else f"{used}."
            refresh_line = "Uses your Exa key" if mine else "No free searches left"
        return {
            "intro": f"The best {services.SHOWN} people Shortlist can find at {company}, "
            f"{services.PAGE_SIZE} a page, grouped by why they could help, each with a note "
            "to send.",
            "can_find": free_now or mine,
            "cost_line": cost_line,
            "refresh_line": refresh_line,
            "refresh_confirm": f"Look further for more people at {company}? This uses "
            f"{free}. Everyone already on the list stays.",
            "replace_label": "Replace",
            "replace_confirm": f"Find someone else at {company}? This uses {free}.",
            "exa_needs_key": not free_now and not mine,
        }
    return {
        "intro": f"Up to {q.SLOTS} people at a time at {company}, with why each one is a "
        "good bet and a note to send.",
        "can_find": bool(left),
        "cost_line": f"Uses up to {q.SLOTS} credits. You have {left} left this month.",
        "refresh_line": f"Up to {q.SLOTS} credits · {left} left this month",
        "refresh_confirm": f"Find {q.SLOTS} more people at {company}? This uses up to "
        f"{q.SLOTS} credits. You have {left} left this month. Everyone already on the "
        "list stays.",
        "replace_label": "Replace (1 credit)",
        "replace_confirm": f"Find someone else at {company}? This uses 1 credit. You have "
        f"{left} left this month.",
    }


def page_of(request: HttpRequest) -> int:
    """The page of people the card is on (sent back by every button on it)."""
    raw = request.POST.get("page") or request.GET.get("page") or "1"
    return int(raw) if raw.isdigit() and 0 < int(raw) < 100 else 1


def card_context(
    user: User,
    job: Job,
    *,
    message: str = "",
    error: str = "",
    auto_notes: bool = True,
    page: int = 1,
) -> dict[str, Any]:
    now = timezone.now()
    cred = services.credential(user)
    has_key = services.usable(cred)
    source = services.source(user)
    left = services.credits_left(cred, now) if cred is not None else None
    listing = services.shortlist(user, job)
    people = listing.shown + listing.left
    pages = max(1, -(-len(listing.shown) // services.PAGE_SIZE))
    page = min(max(page, 1), pages)
    first = (page - 1) * services.PAGE_SIZE
    on_page = {c.id for c in listing.shown[first : first + services.PAGE_SIZE]}
    profile = get_profile(user)
    current = notes.basis(user, job, profile) if people else ""
    found = notes.drafts_for(user, job, [p.id for p in people])
    contacts = emails.for_people(user, job, [p.id for p in people])
    sent_to = personal.email_drafts(user, job, [c.id for c in contacts.values()])
    can_check = email_cards.check_costs(user, job, contacts.values())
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
                email=(
                    email_cards.box(contact, sent_to.get(contact.id), can_check.get(contact.id))
                    if contact
                    else None
                ),
            )
        )
    company = job.display_company
    shown = [c for c in cards if c.person.status != ReferrerCandidate.Status.LEFT]
    this_page = [c for c in shown if c.person.id in on_page]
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
        "cards": this_page,
        "total": len(shown),
        "groups": groups(this_page, college=profile.college_name.strip(), company=company),
        "page": page,
        "pages": pages,
        "next_count": min(services.PAGE_SIZE, len(shown) - page * services.PAGE_SIZE),
        "page_size": services.PAGE_SIZE,
        "can_find_more": len(shown) < services.SHOWN,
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
        "exa_key_url": key_url(job, "exa"),
        "message": message,
        "error": error,
        "linkedin_note_limit": LINKEDIN_NOTE_LIMIT,
        "emails": email_cards.for_people(user, job, listing.shown, contacts),
    }


def _card(request: HttpRequest, job: Job, **kwargs: Any) -> HttpResponse:
    context = card_context(_user(request), job, page=page_of(request), **kwargs)
    return render(request, "referrers/_card.html", context)


@login_required
@require_GET
def card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    return _card(request, _job(request, job_id))


@login_required
@require_POST
def find(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Find people (or, with a search already done, more of them: "Find more people").
    The notes are written by the card's next request, so neither request runs long."""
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
    for people with an address). Never triggers itself again, so a failure
    can't loop."""
    user = _user(request)
    job = _job(request, job_id)
    people = services.shortlist(user, job).shown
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
