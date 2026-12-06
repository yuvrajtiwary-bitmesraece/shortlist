"""Finding work emails with the user's own Hunter key (spec 3.10).

- "Find email" on a person: Email Finder with their first and last name and the
  company. 1 credit, and only if Hunter finds one.
- "Find HR emails" for a job: Domain Search for up to 3 named people in HR. 1 credit
  per email returned.
- "Check": Email Verifier, half a credit.

What's found is kept per (user, job, person), and per (user, job) for HR, so asking
again costs nothing. A search that finds nothing isn't kept: it cost nothing, and
Hunter may know more later. After anything that spends credits, the free account call
says what's left. Lookups for one (user, job) are serialised with an advisory lock,
like referrer searches, so a double click can't spend twice.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.referrers.models import ReferrerCandidate
from shortlist.referrers.ranking import first_name as plain_name
from shortlist.referrers.services import UNNAMED

from . import hunter
from .models import EmailContact

PROVIDER = ApiCredential.Provider.HUNTER
MONTHLY_CREDITS = 50  # Hunter's free plan (spec 2)
HR_LIMIT = 3  # spec 3.10
FIND_COST = 1
VERIFICATIONS = "verifications"  # a provider_usage unit: half a credit each

NO_KEY = "Add your free Hunter key first."
NO_COMPANY = "This job has no company name, so Hunter can't search it."
NO_NAME = "Hunter needs a first and last name, and we only have “{name}”."
NOT_FOUND = "Hunter has no email for {name} at {company}. That used no credits."
NO_HR = "Hunter found no HR emails at {company}. That used no credits."
ALREADY_RUNNING = "A lookup for this job is already running. Give it a few seconds."
TOO_MANY = "That's a lot of lookups in one minute. Try again in a minute."
ALREADY_CHECKED = "Hunter already checked this address."
CHECKED: dict[str, str] = {
    EmailContact.Verification.VALID: "Hunter checked {email}: it works.",
    EmailContact.Verification.INVALID: "Hunter checked {email}: it doesn't exist. Don't "
    "send to it.",
    EmailContact.Verification.RISKY: "Hunter checked {email} but can't be sure it works.",
    EmailContact.Verification.UNKNOWN: "Hunter couldn't finish checking {email}. That used "
    "no credits; try again later.",
}
SETTLED = (EmailContact.Verification.VALID, EmailContact.Verification.INVALID)


@dataclass
class Result:
    message: str = ""
    error: str = ""
    contacts: list[EmailContact] = field(default_factory=list)


# --- The key and its credits ---


def credential(user: User) -> ApiCredential | None:
    return keys.get(user, PROVIDER)


def usable(cred: ApiCredential | None) -> bool:
    return cred is not None and cred.status != ApiCredential.Status.INVALID


def spent(user_id: Any, now: datetime) -> int:
    """Credits we spent this month: lookups, plus half a credit per check, rounded up."""
    checks = keys.used(user_id, PROVIDER, now, unit=VERIFICATIONS)
    return keys.used(user_id, PROVIDER, now) + math.ceil(checks / 2)


def credits_left(cred: ApiCredential, now: datetime | None = None) -> int:
    when = now or timezone.now()
    return keys.credits_left(
        cred, monthly=MONTHLY_CREDITS, now=when, spent=lambda: spent(cred.user_id, when)
    )


def _after_error(cred: ApiCredential, exc: hunter.HunterError, now: datetime) -> None:
    if exc.kind == hunter.INVALID:
        keys.mark(cred, ApiCredential.Status.INVALID)
    elif exc.kind == hunter.OUT_OF_CREDITS:
        keys.mark(cred, ApiCredential.Status.QUOTA_EXHAUSTED)
        keys.record_use(cred, credits_left=0, now=now)


def _refresh(cred: ApiCredential, key: str, now: datetime, used: int) -> None:
    """Ask Hunter what's left (free). If it doesn't answer, take what we just used off
    the last number it gave this month (or, with none, our own count stands)."""
    try:
        left = hunter.credits_left(key)
    except hunter.HunterError:
        left = None
    checked = cred.credits_checked_at
    this_month = checked is not None and keys.period(checked) == keys.period(now)
    if left is None and cred.credits_left is not None and this_month:
        left = max(0, cred.credits_left - used)
    keys.record_use(cred, credits_left=left, now=now)


def _spent_text(used: int, left: int) -> str:
    return f"Used {used} credit{'s' if used != 1 else ''}; {left} left this month."


# --- What we know already ---


def for_people(user: User, job: Job, candidate_ids: list[UUID]) -> dict[UUID, EmailContact]:
    found: dict[UUID, EmailContact] = {}
    if not candidate_ids:
        return found
    rows = EmailContact.objects.filter(user=user, job=job, candidate_id__in=candidate_ids)
    for contact in rows.order_by("created_at"):
        if contact.candidate_id is not None:
            found.setdefault(contact.candidate_id, contact)
    return found


def hr(user: User, job: Job) -> list[EmailContact]:
    rows = EmailContact.objects.filter(user=user, job=job, source=EmailContact.Source.DOMAIN)
    return sorted(rows, key=lambda c: (-(c.confidence or 0), c.created_at))


def target(job: Job, candidate: ReferrerCandidate | None = None) -> tuple[str, str]:
    """The domain (PDL's, when we have it) and the company name, for Hunter."""
    domain = (candidate.company_domain if candidate else "") or job.company_domain
    return domain, job.display_company


def split_name(full_name: str) -> tuple[str, str]:
    """First and last name for the Email Finder, or ("", "") if we don't have both."""
    words = (full_name or "").split()
    if full_name == UNNAMED or len(words) < 2:
        return "", ""
    first, last = plain_name(words[0]), plain_name(words[-1])
    return (first, last) if first and last else ("", "")


def _save(
    user: User,
    job: Job,
    found: hunter.Email,
    *,
    source: str,
    full_name: str,
    position: str,
    candidate: ReferrerCandidate | None = None,
) -> EmailContact:
    contact, created = EmailContact.objects.get_or_create(
        user=user,
        job=job,
        email=found.address,
        defaults={
            "candidate": candidate,
            "full_name": full_name[:200],
            "position": position[:200],
            "confidence": found.confidence,
            "source": source,
            "verification": found.verification,
        },
    )
    if not created and candidate is not None and contact.candidate_id is None:
        contact.candidate = candidate
        contact.save(update_fields=["candidate"])
    return contact


def _start(user: User, now: datetime, cost: int) -> tuple[ApiCredential | None, str]:
    """The usable key, or why we can't go on. Counts against the rate limit."""
    cred = credential(user)
    if cred is None or not usable(cred):
        return None, NO_KEY
    if not ratelimit.hit(user.pk, ratelimit.EMAIL_LOOKUPS, now):
        return None, TOO_MANY
    if credits_left(cred, now) < cost:
        return None, hunter.MESSAGES[hunter.OUT_OF_CREDITS]
    return cred, ""


# --- Find email (a person on the referrers card) ---


def find_for_person(user: User, job: Job, candidate: ReferrerCandidate) -> Result:
    cached = for_people(user, job, [candidate.id]).get(candidate.id)
    if cached is not None:
        return Result(contacts=[cached])
    domain, company = target(job, candidate)
    if not domain and not company:
        return Result(error=NO_COMPANY)
    first, last = split_name(candidate.full_name)
    if not last:
        return Result(error=NO_NAME.format(name=candidate.full_name))
    now = timezone.now()
    cred, why_not = _start(user, now, FIND_COST)
    if cred is None:
        return Result(error=why_not)
    key = keys.reveal(cred)
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            return Result(error=ALREADY_RUNNING)
        cached = for_people(user, job, [candidate.id]).get(candidate.id)
        if cached is not None:  # a double click that waited for the first
            return Result(contacts=[cached])
        try:
            found = hunter.find_email(
                key, first_name=first, last_name=last, domain=domain, company=company
            )
        except hunter.HunterError as exc:
            _after_error(cred, exc, now)
            return Result(error=exc.message)
        if found is None:
            keys.record_use(cred, credits_left=None, now=now)
            name = company or domain
            return Result(message=NOT_FOUND.format(name=candidate.full_name, company=name))
        contact = _save(
            user,
            job,
            found,
            source=EmailContact.Source.FINDER,
            full_name=candidate.full_name,
            position=found.position or candidate.job_title,
            candidate=candidate,
        )
        keys.add_usage(user.pk, PROVIDER, FIND_COST, now)
    _refresh(cred, key, now, FIND_COST)
    message = f"Found {first}'s email. {_spent_text(FIND_COST, credits_left(cred, now))}"
    return Result(message=message, contacts=[contact])


# --- Find HR emails (no person picked) ---


def find_hr(user: User, job: Job) -> Result:
    cached = hr(user, job)
    if cached:
        return Result(contacts=cached)
    domain, company = target(job)
    if not domain and not company:
        return Result(error=NO_COMPANY)
    now = timezone.now()
    cred, why_not = _start(user, now, 1)
    if cred is None:
        return Result(error=why_not)
    limit = min(HR_LIMIT, credits_left(cred, now))
    key = keys.reveal(cred)
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            return Result(error=ALREADY_RUNNING)
        cached = hr(user, job)
        if cached:
            return Result(contacts=cached)
        try:
            found = hunter.hr_emails(key, domain=domain, company=company, limit=limit)
        except hunter.HunterError as exc:
            _after_error(cred, exc, now)
            return Result(error=exc.message)
        if not found:
            keys.record_use(cred, credits_left=None, now=now)
            return Result(message=NO_HR.format(company=company or domain))
        for f in found:
            _save(
                user,
                job,
                f,
                source=EmailContact.Source.DOMAIN,
                full_name=f.full_name,
                position=f.position,
            )
        keys.add_usage(user.pk, PROVIDER, len(found), now)
    _refresh(cred, key, now, len(found))
    n = len(found)
    people = "email" if n == 1 else "emails"
    message = (
        f"Found {n} HR {people} at {company or domain}. {_spent_text(n, credits_left(cred, now))}"
    )
    return Result(message=message, contacts=hr(user, job))


# --- Check an address ---


def verify(user: User, job: Job, contact: EmailContact) -> Result:
    if contact.verification in SETTLED:
        return Result(message=ALREADY_CHECKED, contacts=[contact])
    now = timezone.now()
    cred, why_not = _start(user, now, 1)
    if cred is None:
        return Result(error=why_not)
    key = keys.reveal(cred)
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            return Result(error=ALREADY_RUNNING)
        try:
            status = hunter.verify(key, contact.email)
        except hunter.HunterError as exc:
            _after_error(cred, exc, now)
            return Result(error=exc.message)
        if status != EmailContact.Verification.UNKNOWN:  # an unfinished check is free
            contact.verification = status
            contact.save(update_fields=["verification"])
            keys.add_usage(user.pk, PROVIDER, 1, now, unit=VERIFICATIONS)
    # Half a credit, counted as a whole one until Hunter says otherwise.
    _refresh(cred, key, now, 0 if status == EmailContact.Verification.UNKNOWN else 1)
    return Result(message=CHECKED[status].format(email=contact.email), contacts=[contact])
