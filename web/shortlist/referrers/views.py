# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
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
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.emails import cards as email_cards
from shortlist.emails import services as emails
from shortlist.jobs.mine import lock_or_404
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.outreach import personal
from shortlist.outreach.models import OutreachDraft
from shortlist.outreach.views import LINKEDIN_NOTE_LIMIT, in_words
from shortlist.profiles.services import get_profile
from shortlist.tracker import services as tracker
from shortlist.tracker.models import Application, ApplicationEvent
from shortlist.tracker.views import with_card

from . import links, notes, samples, services
from .models import ReferrerCandidate
from .ranking import first_name

NOTES_FAILED = "We couldn't write the notes just now. Try again in a minute."
TRACKED_EVENTS: dict[str, str] = {
    ReferrerCandidate.Status.REQUEST_SENT: ApplicationEvent.Type.REFERRAL_REQUESTED,
    ReferrerCandidate.Status.ACCEPTED: ApplicationEvent.Type.REQUEST_ACCEPTED,
}
UNKNOWN_STATUS = "That isn't a status we know."
PUT_BACK = "put_back"  # "Undo" on "Left the company"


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


def key_url(job: Job, provider: str = "exa") -> str:
    back = reverse("job_detail", args=[job.id]) + "#referrers"
    return f"{reverse('key_page', args=[provider])}?{urlencode({'next': back})}"


def _costs(user: User, source: str, company: str) -> dict[str, Any]:
    """What a search costs, as the card says it."""
    company = company or "this company"
    intro = (
        f"The best {services.SHOWN} people Shortlist can find at {company}, "
        f"{services.PAGE_SIZE} a page, grouped by why they could help, each with a note to send."
    )
    if source == services.EXA:
        now = timezone.now()
        today = services.exa_left_today(user, now)
        daily = ratelimit.EXA_PEOPLE.max_hits
        spent = services.exa_spent_out(now) if settings.EXA_API_KEY else services.MONTH_SPENT
        free_now = not spent and (today is None or today > 0)
        mine = own.has_own(user, ApiCredential.Provider.EXA)
        if free_now:
            free = "1 of your free searches today" if today is not None else "a free search"
            cost_line = (
                "Free." if today is None else f"Free: {today} of {daily} searches left today."
            )
            refresh_line = "Free" if today is None else f"Free · {today} left today"
        else:
            free = "your own Exa key" if mine else "a search"
            if not spent:
                used = f"You've used today's {daily} free searches"
            elif spent == services.TODAY_SPENT:
                used = "Shortlist's free searches are used up for today: they come back tomorrow"
            else:
                used = "Shortlist's free searches are used up for this month"
            cost_line = f"{used}, so searches now use your own Exa key." if mine else f"{used}."
            refresh_line = "Uses your Exa key" if mine else "No free searches left"
        return {
            "intro": intro,
            "can_find": free_now or mine,
            "cost_line": cost_line,
            "refresh_line": refresh_line,
            "refresh_confirm": f"Look further for more people at {company}? This uses "
            f"{free}. Everyone already on the list stays.",
            "exa_needs_key": not free_now and not mine,
        }
    return {"intro": intro, "can_find": False}


def page_of(request: HttpRequest) -> int:
    """The page of people the card is on (sent back by every button on it)."""
    raw = request.POST.get("page") or request.GET.get("page") or "1"
    return int(raw) if raw.isascii() and raw.isdigit() and 0 < int(raw) < 100 else 1


def card_context(
    user: User,
    job: Job,
    *,
    message: str = "",
    error: str = "",
    auto_notes: bool = True,
    page: int = 1,
) -> dict[str, Any]:
    source = services.source(user)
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
    shown = [c for c in cards if c.person.status != ReferrerCandidate.Status.LEFT]
    this_page = [c for c in shown if c.person.id in on_page]
    return {
        "job": job,
        "company": company,
        "source": source,
        **_costs(user, source, company),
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
        "network_links": links.network_links(company=company),
        "free_links": links.free_links(
            company=company,
            role=services.job_role(job),
            city=services.job_city(job),
            college=profile.college_name.strip(),
        ),
        "samples": samples.PEOPLE if not source else (),
        "sample_company": samples.COMPANY,
        "exa_key_url": key_url(job),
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
def status(request: HttpRequest, job_id: UUID, candidate_id: UUID) -> HttpResponse:
    job = _job(request, job_id)
    candidate = _candidate(request, job, candidate_id)
    new = request.POST.get("status", "")
    with transaction.atomic():
        lock_or_404(_user(request).pk, job.pk)
        locks.reread(candidate, "status", "before_left", "status_changed_at")
        left = candidate.status == ReferrerCandidate.Status.LEFT
        if new == PUT_BACK or (left and new == ReferrerCandidate.Status.SHOWN):
            services.put_back(candidate)  # undoes only "left": the history is as it was
        elif services.set_status(candidate, new):
            _track(_user(request), job, candidate, new)
        else:
            return _card(request, job, error=UNKNOWN_STATUS)
    return with_card(request, job, _card(request, job))


def _track(user: User, job: Job, candidate: ReferrerCandidate, new: str) -> None:
    """The tracker's referral channel (spec 3.11). "Undo" goes back a step: what came
    after it leaves the history, and the step it goes back to isn't written twice."""
    steps = list(TRACKED_EVENTS)
    data = {"candidate_id": str(candidate.id)}
    if new == ReferrerCandidate.Status.SHOWN:
        later = steps
    elif new in steps:
        later = steps[steps.index(new) + 1 :]
    else:
        return  # left the company: what was done stays done
    tracker.unrecord(user, job, events=[TRACKED_EVENTS[s] for s in later], data=data)
    event = TRACKED_EVENTS.get(new)
    if event and not tracker.has_event(user, job, event=event, data=data):
        channel = Application.Channel.REFERRAL
        tracker.record(user, job, channel=channel, event=event, data=data)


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
