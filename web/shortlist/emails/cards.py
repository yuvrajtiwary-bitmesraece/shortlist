# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What the job page's cards show about work emails (spec 3.10, delta 2026-12-08): each
address with where it came from, its email and "Open in Gmail" link, and the button
that looks for them.

Shared by the referrers card (an address per person) and the Email HR card (the
company's inboxes). Nothing is sent from Shortlist: Gmail opens with the email filled
in and the user presses Send.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.outreach import gmail
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate
from shortlist.referrers.ranking import first_name

from . import finder, services
from .models import CompanyMail, EmailContact


@dataclass(frozen=True)
class EmailBox:
    contact: EmailContact
    first_name: str
    draft: OutreachDraft | None
    gmail_url: str = ""
    gmail_cut: bool = False
    mailto_url: str = ""


def box(contact: EmailContact, draft: OutreachDraft | None) -> EmailBox:
    name = first_name(contact.full_name)
    if draft is None:
        return EmailBox(contact, name, None)
    url, cut = gmail.fit_gmail(contact.email, draft.subject, draft.body)
    return EmailBox(
        contact,
        name,
        draft,
        gmail_url=url,
        gmail_cut=cut,
        mailto_url=gmail.mailto_url(contact.email, draft.subject, draft.body),
    )


@dataclass(frozen=True)
class Lookup:
    """For a "Find work emails" button: whether pressing it would find anything new,
    whether it can be pressed today, and what the last look found."""

    can_look: bool
    looks_left: int | None  # None: staff, no daily limit
    mail: CompanyMail | None
    waiting: int  # people (or, on the Email HR card, inboxes) a look would give
    without: int = 0  # people on the card without an address
    # "Search the web for their email", for someone the look found nothing for
    can_search: bool = False  # the buttons show
    searches_left: int | None = None  # None: staff, no daily limit
    searched: frozenset[UUID] = frozenset()  # people already searched for
    search_free: bool = False  # a search now runs on Shortlist's key
    search_ready: bool = False  # it runs at all: on Shortlist's key or the user's own
    # "Guess their address": a common form to test with one email (free)
    can_guess: bool = False
    # "Try another guess", under someone whose address bounced
    can_retry: bool = False
    provider: str = ""  # who runs the company's mail: "Google Workspace", …
    # Once the free share is used up, the user's own Exa key (delta 2026-12-08)
    own_exa: bool = False
    key_url: str = ""


def _base(user: User, job: Job) -> tuple[bool, int | None, CompanyMail | None, bool, bool]:
    """Whether a look can run (free lookups left today, or the user's own Exa key), the
    free ones left, what's known, whether it's fresh, and whether the user has a key."""
    left = ratelimit.left(user, ratelimit.EMAIL_SEARCHES)
    mail = services.mail_for(job)
    mine = own.has_own(user, ApiCredential.Provider.EXA)
    return left is None or left > 0 or mine, left, mail, services.fresh(mail), mine


def _key_url(job: Job) -> str:
    return own.key_url("exa", reverse("job_detail", args=[job.id]) + "#referrers")


def for_people(
    user: User, job: Job, people: Sequence[ReferrerCandidate], has: Mapping[UUID, EmailContact]
) -> Lookup:
    """The referrers card: the people shown on it, and who already has an address."""
    can_look, left, mail, fresh, mine = _base(user, job)
    without = sum(1 for c in people if c.id not in services.working(has))
    if not without:
        waiting = 0
    elif mail is None or not fresh:
        waiting = without
    else:
        waiting = services.would_give(user, job, mail, people, has)
    # The search and guess buttons are under people with no address at all; under one that
    # bounced there's "Try another guess", also when a new look is due.
    nobody = any(c.id not in has for c in people)
    can_search = nobody and not waiting and fresh and services.can_search_person(user, mail)
    searches_left = ratelimit.left(user, ratelimit.EMAIL_PEOPLE) if can_search else None
    search_free = (
        can_search
        and bool(settings.EXA_API_KEY)
        and referrers.exa_budget_left(timezone.now())
        and (searches_left is None or searches_left > 0)
    )
    return Lookup(
        can_look,
        left,
        mail,
        waiting,
        without,
        can_search=can_search,
        searches_left=searches_left,
        searched=frozenset(services.searched_for(user, job)) if can_search else frozenset(),
        search_free=search_free,
        search_ready=search_free or (can_search and mine),
        can_guess=nobody and not waiting and services.can_guess(mail),
        can_retry=any(c.id in has for c in people if c.id not in services.working(has))
        and services.can_guess(mail),
        provider=finder.PROVIDER_NAMES.get(mail.provider, "") if mail else "",
        own_exa=mine,
        key_url=_key_url(job),
    )


def for_inboxes(user: User, job: Job, has_inboxes: bool) -> Lookup:
    """The Email HR card."""
    can_look, left, mail, fresh, mine = _base(user, job)
    if has_inboxes:
        waiting = 0
    elif mail is None or not fresh:
        waiting = 1
    else:
        seen, post = services.seen_for(job, mail), services.in_post(job, mail)
        waiting = len(services.inboxes_in(seen, post))
    return Lookup(can_look, left, mail, waiting, own_exa=mine, key_url=_key_url(job))
