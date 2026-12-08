"""Work emails for a job, from public sources (spec 3.10, delta 2026-12-08).

"Find work emails" (on the referrers card or the Email HR card) looks at what the public
sources say about the company's email domain (emails/finder.py), then gives:

- each person on the referrers card an address: one published with their name or
  fitting it, or else the company's pattern applied to their name, marked *likely*;
- the company's hiring inboxes (careers@, jobs@) and, if it has none, its general
  ones (hello@), for the Email HR card.

No key is needed. What a domain's sources say is kept for 7 days (`CompanyMail`), so a
second look, or another user asking about the same company, costs nothing. Exa's part
(about $0.024 the first time) counts against Shortlist's monthly Exa budget, recorded
like a people search. Lookups for one (user, job) are serialised with an advisory lock,
so a double click runs once.
"""

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.jobs.models import Job
from shortlist.ops import provider_errors
from shortlist.referrers import exa
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.people import company_key

from . import finder
from .models import CompanyMail, EmailContact

FRESH = timedelta(days=7)
INBOXES = 3  # hiring inboxes on the Email HR card (spec 3.10's "up to 3")
LOOKED = "emails"  # a ReferrerSearch step kind: Exa's part of an email lookup

NO_COMPANY = "This job has no company name, so we can't look for its emails."
NO_DOMAIN = (
    "We couldn't tell which website is {company}'s, so we can't look for its emails. "
    "If the job post names the company's site or an address there, it helps."
)
NO_MAIL = "{domain} doesn't seem to take email, so we didn't guess any addresses."
NOTHING = (
    "We found no addresses at {domain} for these people, and too few public ones to tell "
    "how its addresses look. Use LinkedIn for them."
)
IN_POST = "In the job post"
ALREADY_RUNNING = "A lookup for this job is already running. Give it a few seconds."
TOO_MANY = "That's a lot of lookups in one minute. Try again in a minute."
DAILY = "You've used today's free email lookups. More tomorrow."


@dataclass
class Result:
    message: str = ""
    error: str = ""
    contacts: list[EmailContact] = field(default_factory=list)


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
    """The Email HR card's addresses: hiring inboxes first, then general ones (and any
    HR people Hunter found, before Shortlist stopped using it)."""
    rows = EmailContact.objects.filter(
        user=user,
        job=job,
        source__in=(EmailContact.Source.INBOX, EmailContact.Source.DOMAIN),
    )

    def order(c: EmailContact) -> tuple[Any, ...]:
        return (finder.kind(c.email) == finder.GENERAL, -(c.confidence or 0), c.created_at)

    return sorted(rows, key=order)


def mail_for(job: Job) -> CompanyMail | None:
    """What we know about the job's company's email, if anyone looked."""
    if not job.company_domain:
        return None
    return CompanyMail.objects.filter(domain=job.company_domain).first()


def fresh(mail: CompanyMail | None, now: datetime | None = None) -> bool:
    return mail is not None and mail.checked_at >= (now or timezone.now()) - FRESH


def seen_in(mail: CompanyMail) -> list[finder.Seen]:
    return [finder.Seen(**s) for s in mail.seen if isinstance(s, dict)]


def seen_for(job: Job, mail: CompanyMail) -> list[finder.Seen]:
    """What the public sources say, with any address in the job post itself first: the
    one the company asks applicants to write to."""
    post = [finder.Seen(e, "", job.url) for e in finder.addresses(job.description, mail.domain)]
    return finder.dedupe([*post, *seen_in(mail)])


def basis_of(email: str, where: str, post: Collection[str]) -> str:
    if email in post:
        return IN_POST
    return f"Published on {short_url(where)}" if where else "Published"


def inboxes_in(seen: Sequence[finder.Seen]) -> list[finder.Seen]:
    """The hiring inboxes, or if the company publishes none, its general ones."""
    hiring = [s for s in seen if finder.kind(s.email) == finder.HIRING][:INBOXES]
    return hiring or [s for s in seen if finder.kind(s.email) == finder.GENERAL][:2]


def pattern_in(
    mail: CompanyMail, seen: Sequence[finder.Seen], people: Sequence[ReferrerCandidate]
) -> finder.Pattern | None:
    """How the company's addresses look, if enough public ones agree, and only if the
    domain takes email."""
    if mail.mx is False:
        return None
    return finder.infer(finder.samples(seen, [c.full_name for c in people]))


def _matches(
    mail: CompanyMail,
    seen: Sequence[finder.Seen],
    pattern: finder.Pattern | None,
    people: Sequence[ReferrerCandidate],
    has: Mapping[UUID, EmailContact],
) -> Iterator[tuple[ReferrerCandidate, finder.Match]]:
    """An address for each person without one, never one somebody already has (two
    people with the same name would get the same likely address)."""
    taken = {c.email for c in has.values()}
    for c in people:
        if c.id in has:
            continue
        found = finder.match(c.full_name, seen, pattern, mail.domain)
        if found is None or found.email in taken:
            continue
        taken.add(found.email)
        yield c, found


def would_give(
    job: Job,
    mail: CompanyMail,
    people: Sequence[ReferrerCandidate],
    has: Mapping[UUID, EmailContact],
) -> int:
    """How many of these people, without an address yet, a look would give one."""
    seen = seen_for(job, mail)
    return sum(1 for _ in _matches(mail, seen, pattern_in(mail, seen, people), people, has))


# --- Looking ---


def _record(user: User, job: Job, domain: str, cost: float, counts: dict[str, int]) -> None:
    """What Exa's part cost: it goes on the same ledger as people searches, so one
    monthly budget covers both."""
    ReferrerSearch.objects.create(
        user=user,
        job=job,
        company_domain=domain[:200],
        steps={"kind": LOOKED, "counts": counts},
        provider=referrers.EXA,
        cost_usd_micros=round(cost * 1_000_000),
    )


def _domain(job: Job, company: str, exa_key: str) -> tuple[str, float, str]:
    """The company's email domain, what finding it cost, and Exa's error if any."""
    if job.company_domain:
        return job.company_domain, 0.0, ""
    domain = finder.domain_in_post(job.url, job.description, company)
    if domain:
        return domain, 0.0, ""
    key = "".join(company_key(company))
    known = (
        CompanyMail.objects.filter(company_key=key).order_by("-checked_at").first() if key else None
    )
    if known is not None:
        return known.domain, 0.0, ""
    if not exa_key:
        return "", 0.0, ""
    try:
        domain, cost = finder.domain_from_exa(exa_key, company)
    except exa.ExaError as exc:
        return "", 0.0, exc.kind
    return domain, cost, ""


def _look(job: Job, company: str, now: datetime, exa_key: str) -> tuple[CompanyMail | None, float]:
    """What the public sources say about the job's company, fresh or from the last 7
    days, and what asking cost now. Outside services are called in threads; the
    database is only touched here."""
    domain, cost, exa_error = _domain(job, company, exa_key)
    if exa_error:
        provider_errors.record(referrers.EXA, exa_error)
    if not domain:
        return None, cost
    if not job.company_domain:
        job.company_domain = domain[:200]
        Job.objects.filter(pk=job.pk).update(company_domain=job.company_domain)
    known = CompanyMail.objects.filter(domain=domain).first()
    if fresh(known, now):
        return known, cost
    found = finder.discover(domain, company, exa_key=exa_key, github_token=settings.GITHUB_TOKEN)
    if found.exa_error:
        provider_errors.record(referrers.EXA, found.exa_error)
    mail, _ = CompanyMail.objects.update_or_create(
        domain=domain,
        defaults={
            "company_key": "".join(company_key(company))[:200],
            "mx": found.mx,
            "org": found.org[:100],
            "seen": [asdict(s) for s in found.seen],
            "counts": found.counts,
            "checked_at": now,
        },
    )
    return mail, cost + found.cost_usd


def _save(
    user: User,
    job: Job,
    email: str,
    *,
    source: str,
    full_name: str = "",
    position: str = "",
    found_at: str = "",
    basis: str = "",
    confidence: int | None = None,
    candidate: ReferrerCandidate | None = None,
) -> EmailContact:
    contact, created = EmailContact.objects.get_or_create(
        user=user,
        job=job,
        email=email[:254],
        defaults={
            "candidate": candidate,
            "full_name": full_name[:200],
            "position": position[:200],
            "source": source,
            "found_at": found_at[:500] if found_at.startswith("https://") else "",
            "basis": basis[:200],
            "confidence": confidence,
        },
    )
    if not created and candidate is not None and contact.candidate_id is None:
        contact.candidate = candidate
        contact.save(update_fields=["candidate"])
    return contact


def short_url(url: str) -> str:
    """ "https://www.coderabbit.ai/careers?x=1" → "coderabbit.ai/careers"."""
    text = url.split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0].removeprefix("www.")
    return text.rstrip("/")[:120]


@dataclass(frozen=True)
class Given:
    inboxes: int
    public: int
    likely: int
    pattern: finder.Pattern | None


def _give(user: User, job: Job, mail: CompanyMail) -> Given:
    """Save what was found for this user: inboxes, and an address for each person on
    the card (the best 20) who hasn't one yet. Someone moving up from the reserve gets
    theirs from the next press, free from the 7-day cache."""
    seen = seen_for(job, mail)
    post = set(finder.addresses(job.description, mail.domain))
    people = referrers.shortlist(user, job).shown
    inboxes = inboxes_in(seen)
    for s in inboxes:
        hiring = finder.kind(s.email) == finder.HIRING
        _save(
            user,
            job,
            s.email,
            source=EmailContact.Source.INBOX,
            position="Hiring inbox" if hiring else "General inbox",
            found_at=s.where,
            basis=basis_of(s.email, s.where, post),
        )
    pattern = pattern_in(mail, seen, people)
    has = for_people(user, job, [c.id for c in people])
    public = likely = 0
    for c, found in list(_matches(mail, seen, pattern, people, has)):
        if found.how == finder.PUBLIC:
            public += 1
            basis = basis_of(found.email, found.where, post)
            source, confidence = EmailContact.Source.PUBLIC, None
        elif pattern is not None:
            likely += 1
            basis = (
                f"{mail.domain} addresses look like {pattern.describe(mail.domain)} "
                f"({pattern.support} of {pattern.samples} public ones)"
            )
            source = EmailContact.Source.LIKELY
            confidence = round(100 * pattern.support / pattern.samples)
        else:
            continue
        _save(
            user,
            job,
            found.email,
            source=source,
            full_name=c.full_name,
            position=c.job_title,
            found_at=found.where,
            basis=basis,
            confidence=confidence,
            candidate=c,
        )
    return Given(len(inboxes), public, likely, pattern)


def summary(mail: CompanyMail, given: Given) -> str:
    if not given.inboxes and not given.public and given.pattern is None:
        if mail.mx is False:
            return NO_MAIL.format(domain=mail.domain)
        return NOTHING.format(domain=mail.domain)
    parts = []
    if given.inboxes:
        n = given.inboxes
        parts.append(f"{n} inbox{'es' if n != 1 else ''} the company publishes")
    if given.public:
        n = given.public
        parts.append(f"{n} {'person' if n == 1 else 'people'}'s own public address")
    text = f"Found {' and '.join(parts)} at {mail.domain}." if parts else ""
    if given.pattern is not None:
        p, n = given.pattern, given.likely
        text += (
            f" Addresses there look like {p.describe(mail.domain)} ({p.support} of "
            f"{p.samples} public ones), so {n} more {'person has' if n == 1 else 'people have'} "
            "a likely address. Likely means nobody checked it: it can bounce."
        )
    return text.strip()


def find(user: User, job: Job, now: datetime | None = None) -> Result:
    """Look for this job's work emails and give them to the people on the card."""
    when = now or timezone.now()
    company = job.display_company
    if not company:
        return Result(error=NO_COMPANY)
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return Result(error=TOO_MANY)
    if not ratelimit.hit(user, ratelimit.EMAIL_SEARCHES, when):
        return Result(error=DAILY)
    exa_key = settings.EXA_API_KEY if referrers.exa_budget_left(when) else ""
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            ratelimit.refund(user, ratelimit.EMAIL_SEARCHES, when)
            return Result(error=ALREADY_RUNNING)
        mail, cost = _look(job, company, when, exa_key)
        if cost:
            _record(user, job, mail.domain if mail else "", cost, mail.counts if mail else {})
        if mail is None:
            return Result(error=NO_DOMAIN.format(company=company))
        given = _give(user, job, mail)
    return Result(message=summary(mail, given), contacts=hr(user, job))
