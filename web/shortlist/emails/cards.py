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

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.jobs.models import Job
from shortlist.outreach import gmail
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers.models import ReferrerCandidate
from shortlist.referrers.ranking import first_name

from . import services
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


def _base(user: User, job: Job) -> tuple[bool, int | None, CompanyMail | None, bool]:
    left = ratelimit.left(user, ratelimit.EMAIL_SEARCHES)
    mail = services.mail_for(job)
    return left is None or left > 0, left, mail, services.fresh(mail)


def for_people(
    user: User, job: Job, people: Sequence[ReferrerCandidate], has: Mapping[UUID, EmailContact]
) -> Lookup:
    """The referrers card: the people shown on it, and who already has an address."""
    can_look, left, mail, fresh = _base(user, job)
    without = sum(1 for c in people if c.id not in has)
    if not without:
        waiting = 0
    elif mail is None or not fresh:
        waiting = without
    else:
        waiting = services.would_give(job, mail, people, has)
    return Lookup(can_look, left, mail, waiting, without)


def for_inboxes(user: User, job: Job, has_inboxes: bool) -> Lookup:
    """The Email HR card."""
    can_look, left, mail, fresh = _base(user, job)
    if has_inboxes:
        waiting = 0
    elif mail is None or not fresh:
        waiting = 1
    else:
        waiting = len(services.inboxes_in(services.seen_for(job, mail)))
    return Lookup(can_look, left, mail, waiting)
