"""Work emails for a job, from public sources (spec 3.10, delta 2026-12-08).

"Find work emails" (on the referrers card or the Email HR card) looks at what the public
sources say about the company's email domain (emails/finder.py), then gives:

- each person on the referrers card an address: one published with their name or
  fitting it, or else the company's pattern applied to their name, marked *likely*;
- the company's hiring inboxes (careers@, jobs@) and, if it has none, its general
  ones (hello@), for the Email HR card.

"Search the web for their email", under someone the look found nothing for, searches
for pages that give that person's address (finder.person). What it turns up joins what's
known about the domain, so it can also show the company's pattern, and everyone without
an address gets a likely one.

No key is needed. What a domain's sources say is kept for 7 days (`CompanyMail`), so a
second look, or another user asking about the same company, costs nothing. Exa's part
(about $0.034 the first time, $0.012 a person) counts against Shortlist's monthly Exa
budget, recorded like a people search. Lookups for one (user, job) are serialised with
an advisory lock, so a double click runs once.
"""

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.referrers import exa
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.people import company_key
from shortlist.referrers.ranking import first_name

from . import finder
from .models import CompanyMail, EmailContact

FRESH = timedelta(days=7)
INBOXES = 3  # hiring inboxes on the Email HR card (spec 3.10's "up to 3")
LOOKED = "emails"  # a ReferrerSearch step kind: Exa's part of an email lookup
LOOKED_FOR = "email_person"  # and a web search for one person's address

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
DAILY = (
    "You've used today's free email lookups. Add your own free Exa key to keep going, or "
    "come back tomorrow."
)
# A web search for one person's address
NOT_ON_CARD = "That person isn't on the card any more."
LOOK_FIRST = "Press “Find their work emails” first: it looks at the company's public addresses."
HAS_ONE = "{first} already has an address."
SEARCHED = "We already searched the web for {first}'s address at {domain}."
NO_BUDGET = (
    "Shortlist's free web searches are used up for this month. Add your own free Exa key "
    "to keep going; Shortlist's come back on the 1st."
)
PEOPLE_DAILY = (
    "You've used today's free web searches for addresses. Add your own free Exa key to "
    "keep going, or come back tomorrow."
)
WEB_FAILED = "The web search didn't answer. Try again in a minute."
PERSON_FOUND = "Found {first}'s address, published on {where}."
PERSON_LIKELY = (
    "Nothing on the web gives {first}'s own address, but what turned up shows how "
    "{domain}'s addresses look, so {first} has a likely one. Likely means nobody checked "
    "it: it can bounce."
)
PERSON_NONE = "No page on the web gives {first}'s address at {domain}. Use LinkedIn for them."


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


def names_for(user: User, job: Job) -> list[str]:
    """Everyone found at the job's company for this user, shown or in reserve: the more
    names, the more public addresses can be told apart as someone's."""
    rows = ReferrerCandidate.objects.filter(user=user, job=job).values_list("full_name", flat=True)
    return list(dict.fromkeys(rows))


def pattern_in(
    mail: CompanyMail, seen: Sequence[finder.Seen], names: Sequence[str]
) -> finder.Pattern | None:
    """How the company's addresses look: the form its mail server accepted for someone
    (emails/checks.py), else the one enough public addresses agree on; only if the
    domain takes email."""
    if mail.mx is False:
        return None
    if mail.server_form in finder.FORMATS:
        return finder.Pattern(mail.server_form, 0, 0, checked=True)
    return finder.infer(finder.samples(seen, names))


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
    user: User,
    job: Job,
    mail: CompanyMail,
    people: Sequence[ReferrerCandidate],
    has: Mapping[UUID, EmailContact],
) -> int:
    """How many of these people, without an address yet, a look would give one."""
    seen = seen_for(job, mail)
    pattern = pattern_in(mail, seen, names_for(user, job))
    return sum(1 for _ in _matches(mail, seen, pattern, people, has))


def searched_for(user: User, job: Job) -> set[UUID]:
    """The people this user had Shortlist search the web for, on this job."""
    rows = ReferrerSearch.objects.filter(user=user, job=job, steps__kind=LOOKED_FOR).values_list(
        "steps__candidate", flat=True
    )
    out = set()
    for value in rows:
        try:
            out.add(UUID(str(value)))
        except ValueError:
            continue
    return out


# --- Looking ---


def _record(
    user: User,
    job: Job,
    domain: str,
    cost: float,
    counts: dict[str, int],
    candidate: ReferrerCandidate | None = None,
    *,
    paid: own.Turn,
) -> None:
    """What Exa's part cost: it goes on the same ledger as people searches, so one
    monthly budget covers both (a search on the user's own key is recorded, but not
    against it). A search for one person also says who, so the card doesn't offer it
    twice."""
    steps: dict[str, Any] = {"kind": LOOKED, "counts": counts}
    if candidate is not None:
        steps = {"kind": LOOKED_FOR, "candidate": str(candidate.id), "counts": counts}
    ReferrerSearch.objects.create(
        user=user,
        job=job,
        company_domain=domain[:200],
        steps=steps,
        provider=referrers.exa_ledger(paid),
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


def _look(
    job: Job, company: str, now: datetime, paid: own.Turn
) -> tuple[CompanyMail | None, float, str]:
    """What the public sources say about the job's company, fresh or from the last 7
    days, what asking cost now, and what to tell the user if their own Exa key failed.
    Outside services are called in threads; the database is only touched here."""
    domain, cost, exa_error = _domain(job, company, paid.key)
    trouble = referrers.exa_trouble(paid, [exa_error], now) if exa_error else ""
    if not domain:
        return None, cost, trouble
    if not job.company_domain:
        job.company_domain = domain[:200]
        Job.objects.filter(pk=job.pk).update(company_domain=job.company_domain)
    known = CompanyMail.objects.filter(domain=domain).first()
    if fresh(known, now):
        return known, cost, trouble
    found = finder.discover(domain, company, exa_key="" if trouble else paid.key)
    if found.exa_error:
        trouble = referrers.exa_trouble(paid, [found.exa_error], now) or trouble
    mail, _ = CompanyMail.objects.update_or_create(
        domain=domain,
        defaults={
            "company_key": "".join(company_key(company))[:200],
            "mx": found.mx,
            "seen": [asdict(s) for s in found.seen],
            "counts": found.counts,
            "checked_at": now,
        },
    )
    return mail, cost + found.cost_usd, trouble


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


def give(user: User, job: Job, mail: CompanyMail) -> Given:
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
    pattern = pattern_in(mail, seen, names_for(user, job))
    has = for_people(user, job, [c.id for c in people])
    public = likely = 0
    for c, found in list(_matches(mail, seen, pattern, people, has)):
        if found.how == finder.PUBLIC:
            public += 1
            basis = basis_of(found.email, found.where, post)
            source, confidence = EmailContact.Source.PUBLIC, None
        elif pattern is not None:
            likely += 1
            source = EmailContact.Source.LIKELY
            if pattern.checked:
                basis = (
                    f"{mail.domain}'s mail server accepted an address like "
                    f"{pattern.describe(mail.domain)}"
                )
                confidence = None
            else:
                basis = (
                    f"{mail.domain} addresses look like {pattern.describe(mail.domain)} "
                    f"({pattern.support} of {pattern.samples} public ones)"
                )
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
        why = (
            "its mail server accepted one"
            if p.checked
            else f"{p.support} of {p.samples} public ones"
        )
        text += (
            f" Addresses there look like {p.describe(mail.domain)} ({why}), so {n} more "
            f"{'person has' if n == 1 else 'people have'} a likely address. Likely means "
            "nobody checked it: it can bounce."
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
    # Shortlist's Exa key while today's free lookups and the month's budget last, then
    # the user's own; with neither (budget used up), the lookup goes on without Exa.
    paid = referrers.exa_turn(user, ratelimit.EMAIL_SEARCHES, when)
    if not paid.key and paid.why == own.DAILY:
        return Result(error=DAILY)
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            own.give_back(user, ratelimit.EMAIL_SEARCHES, paid, when)
            return Result(error=ALREADY_RUNNING)
        mail, cost, trouble = _look(job, company, when, paid)
        if cost:
            domain, counts = (mail.domain, mail.counts) if mail else ("", {})
            _record(user, job, domain, cost, counts, paid=paid)
        if mail is None:
            return Result(error=trouble or NO_DOMAIN.format(company=company))
        given = give(user, job, mail)
    text = summary(mail, given)
    if paid.own and cost:
        text += f" {referrers.EXA_USED_OWN}"
    return Result(message=text, error=trouble, contacts=hr(user, job))


# --- One person ---


def can_search_person(user: User, mail: CompanyMail | None) -> bool:
    """Whether "Search the web for their email" makes sense: the company's addresses
    were looked at, it takes email, and there's an Exa key to search with (Shortlist's,
    or the user's own)."""
    return mail is not None and mail.mx is not False and referrers.exa_ready(user)


def _merge(mail: CompanyMail, seen: Sequence[finder.Seen]) -> None:
    """What a search for one person turned up joins what's known about the domain, so
    it helps everyone (until the next full look, a week on, starts afresh)."""
    if not seen:
        return
    mail.seen = [asdict(s) for s in finder.dedupe([*seen_in(mail), *seen])][:300]
    mail.counts = {**mail.counts, "person": int(mail.counts.get("person", 0)) + len(seen)}
    mail.save(update_fields=["seen", "counts"])


def find_person(user: User, job: Job, candidate_id: UUID, now: datetime | None = None) -> Result:
    """Search the web for one person's address on the card ("Search the web for their
    email"), after the company's own look found none for them."""
    when = now or timezone.now()
    people = referrers.shortlist(user, job).shown
    person = next((c for c in people if c.id == candidate_id), None)
    if person is None:
        return Result(error=NOT_ON_CARD)
    first = first_name(person.full_name) or person.full_name
    mail = mail_for(job)
    if mail is None:
        return Result(error=LOOK_FIRST)
    if mail.mx is False:
        return Result(error=NO_MAIL.format(domain=mail.domain))
    if for_people(user, job, [person.id]):
        return Result(message=HAS_ONE.format(first=first))
    if person.id in searched_for(user, job):
        return Result(message=SEARCHED.format(first=first, domain=mail.domain))
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return Result(error=TOO_MANY)
    paid = referrers.exa_turn(user, ratelimit.EMAIL_PEOPLE, when)
    if not paid.key:
        own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
        return Result(error=PEOPLE_DAILY if paid.why == own.DAILY else NO_BUDGET)
    with transaction.atomic():
        if not locks.try_xact_lock("emails", user.pk, job.pk):
            own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
            return Result(error=ALREADY_RUNNING)
        try:
            seen, cost = finder.person(paid.key, person.full_name, mail.domain)
        except exa.ExaError as exc:
            own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
            return Result(error=referrers.exa_trouble(paid, [exc.kind], when) or WEB_FAILED)
        counts = {"person": len(seen)}
        _record(user, job, mail.domain, cost, counts, candidate=person, paid=paid)
        before = len(for_people(user, job, [c.id for c in people]))
        _merge(mail, seen)
        give(user, job, mail)
        has = for_people(user, job, [c.id for c in people])
    return Result(message=_found_for(person, first, mail, has, len(has) - before - 1))


def _found_for(
    person: ReferrerCandidate,
    first: str,
    mail: CompanyMail,
    has: Mapping[UUID, EmailContact],
    others: int,
) -> str:
    contact = has.get(person.id)
    if contact is None:
        text = PERSON_NONE.format(first=first, domain=mail.domain)
        others += 1  # nobody's address was theirs
    elif contact.source == EmailContact.Source.PUBLIC:
        text = PERSON_FOUND.format(first=first, where=short_url(contact.found_at) or mail.domain)
    else:
        text = PERSON_LIKELY.format(first=first, domain=mail.domain)
    if others > 0:
        text += f" {others} more {'person' if others == 1 else 'people'} on the card got one too."
    return text
