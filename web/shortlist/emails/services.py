# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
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

When nothing public shows how the company's addresses look, "Guess their address" under
one person gives the common forms one at a time (delta 2026-12-08). The user sends one
email and tells us what happened: "It bounced" moves on to the next form; "It went
through" shows the form, so everyone on the card gets an address in it. What users tell
us is counted per domain and form (`MailForm`, no addresses), so the next person asking
about that company starts from it.

No key is needed. What a domain's sources say is kept for 7 days (`CompanyMail`), so a
second look, or another user asking about the same company, costs nothing. Exa's part
(about $0.034 the first time, $0.012 a person) counts against Shortlist's monthly Exa
budget, recorded like a people search. Lookups for one (user, job) are serialised with
an advisory lock, so a double click runs once.
"""

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit, request_cache
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.referrers import exa
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.people import company_key
from shortlist.referrers.ranking import first_name

from . import domains, finder
from .models import CompanyMail, EmailContact, MailForm

FRESH = timedelta(days=7)
# A look without Exa's part is looked again sooner: Exa didn't answer, or there was no
# free search left to ask it with.
AFTER_ERROR = timedelta(hours=1)
WITHOUT_EXA = timedelta(days=1)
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
    "how its addresses look."
)
TRY_ONE = (
    "Press “Guess their address” under the person you most want to reach, send them your "
    "email, and tell us whether it bounced: one email that goes through gives everyone on "
    "the card an address."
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
NO_BUDGET_TODAY = (
    "Shortlist's free web searches are used up for today: they come back tomorrow. Add "
    "your own free Exa key to keep going now."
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
# Guessing one person's address, and what the user saw after sending
GUESSED = (
    "Try {email}. It's a guess: send your email to {first}, then tell us whether it "
    "bounced. Gmail says “Address not found” within a few minutes if it did."
)
NO_MORE = (
    "We've tried every common form of {first}'s name at {domain}. Write to them on "
    "LinkedIn instead."
)
NO_NAME = (
    "“{name}” isn't enough of a name to make an address from. Write to them on LinkedIn instead."
)
BOUNCED = (
    "Marked as bounced, so {first} won't get a follow-up there. Press “Try another guess” "
    "for the next form, or write to them on LinkedIn."
)
BOUNCED_PUBLIC = (
    "Marked as bounced, so {first} won't get a follow-up there. The address was public, "
    "so {first} may have left: write to them on LinkedIn."
)
WENT = "Marked as went through. Thanks: that helps everyone who writes to {domain}."
WENT_ALL = (
    "Marked as went through, so {domain}'s addresses look like {form}: {n} more "
    "{people} on the card got an address in that form."
)
UNDONE = "Undone."


@dataclass
class Result:
    message: str = ""
    error: str = ""
    contacts: list[EmailContact] = field(default_factory=list)


# --- What we know already ---


def for_people(user: User, job: Job, candidate_ids: list[UUID]) -> dict[UUID, EmailContact]:
    """Each person's address: the first one that didn't bounce, or if all of theirs did,
    the newest (the card says so and offers another guess)."""
    found: dict[UUID, EmailContact] = {}
    if not candidate_ids:
        return found
    rows = EmailContact.objects.filter(user=user, job=job, candidate_id__in=candidate_ids)
    for contact in rows.order_by("created_at"):
        if contact.candidate_id is None:
            continue
        current = found.get(contact.candidate_id)
        if current is None or current.outcome == EmailContact.Outcome.BOUNCED:
            found[contact.candidate_id] = contact
    return found


def working(has: Mapping[UUID, EmailContact]) -> dict[UUID, EmailContact]:
    """The people whose address didn't bounce."""
    return {k: c for k, c in has.items() if c.outcome != EmailContact.Outcome.BOUNCED}


def taken_by(user: User, job: Job) -> set[str]:
    """Every address this user has for this job, bounced ones too: never given twice."""
    return set(EmailContact.objects.filter(user=user, job=job).values_list("email", flat=True))


def hr(user: User, job: Job) -> list[EmailContact]:
    """The Email HR card's addresses: hiring inboxes first, then general ones."""
    rows = EmailContact.objects.filter(user=user, job=job, source=EmailContact.Source.INBOX)

    def order(c: EmailContact) -> tuple[Any, ...]:
        return (finder.kind(c.email) == finder.GENERAL, -(c.confidence or 0), c.created_at)

    return sorted(rows, key=order)


def mail_for(job: Job) -> CompanyMail | None:
    """What we know about the job's company's email, if anyone looked. Read once per
    request (the people and HR cards both ask); the two writers below forget it."""
    domain = job.company_domain
    if not domain:
        return None
    return request_cache.get_or_make(
        _mail_key(domain), lambda: CompanyMail.objects.filter(domain=domain).first()
    )


def _mail_key(domain: str) -> tuple[str, str]:
    return ("company_mail", domain)


def fresh(mail: CompanyMail | None, now: datetime | None = None) -> bool:
    return mail is not None and mail.checked_at >= (now or timezone.now()) - FRESH


def seen_in(mail: CompanyMail) -> list[finder.Seen]:
    return [finder.Seen(**s) for s in mail.seen if isinstance(s, dict)]


def seen_for(job: Job, mail: CompanyMail) -> list[finder.Seen]:
    """What the public sources say, with any address in the job post itself first: the
    one the company asks applicants to write to."""
    post = finder.found_in(job.description, mail.domain, job.url)
    return finder.dedupe([*post, *seen_in(mail)])


def in_post(job: Job, mail: CompanyMail) -> set[str]:
    return set(finder.addresses(job.description, mail.domain))


def basis_of(email: str, where: str, post: Collection[str]) -> str:
    if email in post:
        return IN_POST
    return f"Published on {short_url(where)}" if where else "Published"


def inboxes_in(seen: Sequence[finder.Seen], post: Collection[str] = ()) -> list[finder.Seen]:
    """Where to write about the job: the addresses in the job post, whoever's they are
    ("send your CV to priya.nair@…"), then the hiring inboxes; or if there are none, the
    company's general ones."""
    asked = [s for s in seen if s.email in post and finder.kind(s.email) != finder.SKIP]
    hiring = [s for s in seen if finder.kind(s.email) == finder.HIRING and s not in asked]
    found = [*asked, *hiring][:INBOXES]
    return found or [s for s in seen if finder.kind(s.email) == finder.GENERAL][:2]


INBOX_LABELS = {
    finder.HIRING: "Hiring inbox",
    finder.GENERAL: "General inbox",
    finder.PERSON: "Named in the job post",
}


def names_for(user: User, job: Job) -> list[str]:
    """Everyone found at the job's company for this user, shown or in reserve: the more
    names, the more public addresses can be told apart as someone's."""
    rows = ReferrerCandidate.objects.filter(user=user, job=job).values_list("full_name", flat=True)
    return list(dict.fromkeys(rows))


# --- What users' emails showed (delta 2026-12-08) ---


def forms_at(domain: str) -> dict[str, MailForm]:
    return {f.form: f for f in MailForm.objects.filter(domain=domain)}


def ruled_out(row: MailForm | None) -> bool:
    """Bounced for two people and never went through: not the company's form, whatever
    the public addresses suggest (one bounce can be someone who left)."""
    return row is not None and row.bounced >= 2 and row.went == 0


def sent_pattern(forms: Mapping[str, MailForm]) -> finder.Pattern | None:
    """The form emails went through in, if one stands out: it went through more often
    than it bounced, and more often than any other form did."""
    good = sorted(
        (f for f in forms.values() if f.went > f.bounced), key=lambda f: (-f.went, f.bounced)
    )
    if not good or (len(good) > 1 and good[1].went == good[0].went):
        return None
    best = good[0]
    return finder.Pattern(best.form, best.went, best.went + best.bounced, sent=True)


def learned_order() -> list[str]:
    """The forms to guess in: those shown at more companies (by public addresses or by
    emails that went through) first."""
    rows = MailForm.objects.filter(Q(public=True) | Q(went__gt=F("bounced")))
    return finder.guess_order(Counter(rows.values_list("form", flat=True)))


def _count(domain: str, form: str, outcome: str, by: int, now: datetime) -> None:
    """One more (or, undone, one fewer) email in this form that went or bounced."""
    MailForm.objects.bulk_create(
        [MailForm(domain=domain, form=form, updated_at=now)], ignore_conflicts=True
    )
    column = "went" if outcome == EmailContact.Outcome.WENT else "bounced"
    MailForm.objects.filter(domain=domain, form=form).update(
        **{column: Greatest(F(column) + by, 0)}, updated_at=now
    )


def _note_public(domain: str, form: str, now: datetime) -> None:
    MailForm.objects.bulk_create(
        [MailForm(domain=domain, form=form, public=True, updated_at=now)],
        update_conflicts=True,
        unique_fields=["domain", "form"],
        update_fields=["public", "updated_at"],
    )


def pattern_in(
    mail: CompanyMail, seen: Sequence[finder.Seen], names: Sequence[str]
) -> finder.Pattern | None:
    """How the company's addresses look, only if the domain takes email: the one enough
    public addresses agree on, unless emails to it kept bouncing; else the one emails
    that users sent went through in."""
    if mail.mx is False:
        return None
    forms = forms_at(mail.domain)
    public = finder.infer(finder.samples(seen, names))
    if public is not None and not ruled_out(forms.get(public.form)):
        return public
    return sent_pattern(forms)


def describe(pattern: finder.Pattern, domain: str) -> str:
    """Why a likely address is likely."""
    if pattern.sent:
        return (
            f"Emails to {pattern.describe(domain)} went through for Shortlist users "
            f"({pattern.support} of {pattern.samples} sent)"
        )
    return (
        f"{domain} addresses look like {pattern.describe(domain)} "
        f"({pattern.support} of {pattern.samples} public ones)"
    )


def _matches(
    mail: CompanyMail,
    seen: Sequence[finder.Seen],
    pattern: finder.Pattern | None,
    people: Sequence[ReferrerCandidate],
    has: Mapping[UUID, EmailContact],
    taken_by_all: Collection[str] = (),
) -> Iterator[tuple[ReferrerCandidate, finder.Match]]:
    """An address for each person without one that works, never one this user already has
    (two people with the same name would get the same likely address, and one that
    bounced isn't given again)."""
    taken = {c.email for c in has.values()} | set(taken_by_all)
    works = working(has)
    for c in people:
        if c.id in works:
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
    taken = taken_by(user, job)
    return sum(1 for _ in _matches(mail, seen, pattern, people, has, taken))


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
    job: Job | None,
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
    referrers.forget_exa_spent()


def _domain(job: Job, company: str, exa_key: str) -> tuple[str, float, str, bool]:
    """The company's email domain, what finding it cost, Exa's error if any, and
    whether Exa's company search named it (rather than this user's job post)."""
    domain = domains.known(job, company)
    if domain:
        return domain, 0.0, "", False
    if not exa_key:
        return "", 0.0, "", False
    try:
        domain, cost = finder.domain_from_exa(exa_key, company)
    except exa.ExaError as exc:
        return "", 0.0, exc.kind, False
    return domain, cost, "", bool(domain)


def _look(
    job: Job, company: str, now: datetime, paid: own.Turn
) -> tuple[CompanyMail | None, float, str]:
    """What the public sources say about the job's company, fresh or from the last 7
    days, what asking cost now, and what to tell the user if their own Exa key failed.
    Outside services are called in threads; the database is only touched here."""
    domain, cost, exa_error, from_exa = _domain(job, company, paid.key)
    trouble = referrers.exa_trouble(paid, [exa_error], now) if exa_error else ""
    if not domain:
        return None, cost, trouble
    domains.remember(job, domain)
    known = CompanyMail.objects.filter(domain=domain).first()
    if fresh(known, now):
        return known, cost, trouble
    found = finder.discover(domain, company, exa_key="" if trouble else paid.key)
    if found.exa_error:
        trouble = referrers.exa_trouble(paid, [found.exa_error], now) or trouble
    seen, checked_at = found.seen, now
    if found.exa_error or trouble or not paid.key:
        # Exa's half is missing. This row is everyone's, for a week: keep what the last
        # look found, and look again soon.
        seen = finder.dedupe([*found.seen, *(seen_in(known) if known else [])])[:300]
        wait = AFTER_ERROR if found.exa_error or trouble else WITHOUT_EXA
        checked_at = now - FRESH + wait
    # The company's name goes on the row (so others' jobs for it reuse this domain,
    # domains.looked_up) only when Exa's company search named the domain. A domain from
    # a pasted post or a company name is what that user wrote: anyone could register
    # "acmecareers.com" and point everyone's Acme jobs at it (security audit, 2026-12-09).
    key = "".join(company_key(company))[:200] if from_exa else (known.company_key if known else "")
    mail, _ = CompanyMail.objects.update_or_create(
        domain=domain,
        defaults={
            "company_key": key,
            "mx": found.mx,
            "provider": found.provider[:20],
            "seen": [asdict(s) for s in seen],
            "counts": found.counts,
            "checked_at": checked_at,
        },
    )
    request_cache.forget(_mail_key(domain))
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
    form: str = "",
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
            "form": form,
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
    left: int = 0  # people on the card still without an address that works


def _give(user: User, job: Job, mail: CompanyMail) -> Given:
    """Save what was found for this user: inboxes, and an address for each person on
    the card (the best 20) who hasn't one yet. Someone moving up from the reserve gets
    theirs from the next press, free from the 7-day cache."""
    seen = seen_for(job, mail)
    post = in_post(job, mail)
    people = referrers.shortlist(user, job).shown
    inboxes = inboxes_in(seen, post)
    for s in inboxes:
        _save(
            user,
            job,
            s.email,
            source=EmailContact.Source.INBOX,
            full_name=s.name,
            position=INBOX_LABELS.get(finder.kind(s.email), ""),
            found_at=s.where,
            basis=basis_of(s.email, s.where, post),
        )
    pattern = pattern_in(mail, seen, names_for(user, job))
    if pattern is not None and not pattern.sent:
        _note_public(mail.domain, pattern.form, timezone.now())
    has = for_people(user, job, [c.id for c in people])
    public = likely = 0
    for c, found in list(_matches(mail, seen, pattern, people, has, taken_by(user, job))):
        if found.how == finder.PUBLIC:
            public += 1
            basis = basis_of(found.email, found.where, post)
            source, confidence = EmailContact.Source.PUBLIC, None
            form = form_of(found.email, c.full_name)
        elif pattern is not None:
            likely += 1
            basis = describe(pattern, mail.domain)
            source = EmailContact.Source.LIKELY
            confidence = round(100 * pattern.support / pattern.samples)
            form = pattern.form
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
            form=form,
        )
    left = sum(1 for c in people if c.id not in working(has)) - public - likely
    return Given(len(inboxes), public, likely, pattern, left)


def form_of(email: str, name: str) -> str:
    """The one form this person's name makes this address in, if just one does."""
    forms = finder.fits(email.split("@", 1)[0], *finder.name_parts(name))
    return next(iter(forms)) if len(forms) == 1 else ""


def summary(mail: CompanyMail, given: Given) -> str:
    if not given.inboxes and not given.public and given.pattern is None:
        if mail.mx is False:
            return NO_MAIL.format(domain=mail.domain)
        return f"{NOTHING.format(domain=mail.domain)} {TRY_ONE}"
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
        form = p.describe(mail.domain)
        if p.sent:
            lead = (
                f" Emails that Shortlist users sent to {form} went through "
                f"({p.support} of {p.samples})"
            )
        else:
            lead = f" Addresses there look like {form} ({p.support} of {p.samples} public ones)"
        text += (
            f"{lead}, so {n} more {'person has' if n == 1 else 'people have'} a likely "
            "address. Likely means nobody checked it: it can bounce."
        )
    elif mail.mx is not False and given.left > 0:
        text += f" {TRY_ONE}"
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
    # Claimed, not locked in a transaction: the look waits on company sites, DNS and
    # Exa for seconds, and holds no database connection meanwhile.
    with locks.held("emails", user.pk, job.pk) as ours:
        if not ours:
            own.give_back(user, ratelimit.EMAIL_SEARCHES, paid, when)
            return Result(error=ALREADY_RUNNING)
        mail, cost, trouble = _look(job, company, when, paid)
        with transaction.atomic():
            kept = still_has(user.pk, job.pk)
            if cost:
                domain, counts = (mail.domain, mail.counts) if mail else ("", {})
                _record(user, job if kept else None, domain, cost, counts, paid=paid)
            else:
                # Exa wasn't asked (the domain and its addresses were known from the last
                # 7 days, or there was no budget) or it failed: not a free search used.
                own.give_back(user, ratelimit.EMAIL_SEARCHES, paid, when)
            if mail is None:
                return Result(error=trouble or NO_DOMAIN.format(company=company))
            if not kept:
                return Result()
            given = _give(user, job, mail)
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
    if not seen or not locks.reread(mail, "seen", "counts"):
        return
    mail.seen = [asdict(s) for s in finder.dedupe([*seen_in(mail), *seen])][:300]
    mail.counts = {**mail.counts, "person": int(mail.counts.get("person", 0)) + len(seen)}
    mail.save(update_fields=["seen", "counts"])
    request_cache.forget(_mail_key(mail.domain))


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
    if working(for_people(user, job, [person.id])):
        return Result(message=HAS_ONE.format(first=first))
    if person.id in searched_for(user, job):
        return Result(message=SEARCHED.format(first=first, domain=mail.domain))
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return Result(error=TOO_MANY)
    paid = referrers.exa_turn(user, ratelimit.EMAIL_PEOPLE, when)
    if not paid.key:
        own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
        if paid.why == own.DAILY:
            return Result(error=PEOPLE_DAILY)
        return Result(
            error=referrers.exa_spent_message(when, month=NO_BUDGET, today=NO_BUDGET_TODAY)
        )
    with locks.held("emails", user.pk, job.pk) as ours:
        if not ours:
            own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
            return Result(error=ALREADY_RUNNING)
        if person.id in searched_for(user, job):  # by a click just before this one
            own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
            return Result(message=SEARCHED.format(first=first, domain=mail.domain))
        try:
            seen, cost = finder.person(paid.key, person.full_name, mail.domain)
        except exa.ExaError as exc:
            own.give_back(user, ratelimit.EMAIL_PEOPLE, paid, when)
            return Result(error=referrers.exa_trouble(paid, [exc.kind], when) or WEB_FAILED)
        with transaction.atomic():
            counts = {"person": len(seen)}
            kept = still_has(user.pk, job.pk)
            holder = job if kept else None
            _record(user, holder, mail.domain, cost, counts, candidate=person, paid=paid)
            _merge(mail, seen)
            if not kept:
                return Result()
            before = len(for_people(user, job, [c.id for c in people]))
            _give(user, job, mail)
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


# --- Guessing one person's address, and what happened when the user sent to it ---


def can_guess(mail: CompanyMail | None) -> bool:
    """Whether "Guess their address" makes sense: the company's addresses were looked
    at and it takes email. Free: no outside service is asked."""
    return mail is not None and mail.mx is not False


def guess(user: User, job: Job, candidate_id: UUID, now: datetime | None = None) -> Result:
    """The next common form of this person's name at the company's domain, for the user
    to test with one email: forms that work at more companies first, never one tried
    for them already."""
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
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return Result(error=TOO_MANY)
    with locks.held("emails", user.pk, job.pk) as ours, transaction.atomic():
        if not ours:
            return Result(error=ALREADY_RUNNING)
        if not still_has(user.pk, job.pk):
            return Result()
        theirs = list(EmailContact.objects.filter(user=user, job=job, candidate=person))
        if any(c.outcome != EmailContact.Outcome.BOUNCED for c in theirs):
            return Result(message=HAS_ONE.format(first=first))
        name = finder.guess_parts(person.full_name)
        if len(name[0]) < 2:
            return Result(message=NO_NAME.format(name=person.full_name))
        tried = {c.form for c in theirs if c.form}
        for c in theirs:
            tried |= finder.fits(c.email.split("@", 1)[0], *name)
        forms = forms_at(mail.domain)
        bounced_here = {f for f, row in forms.items() if row.bounced > row.went}
        order = learned_order()
        pattern = pattern_in(mail, seen_for(job, mail), names_for(user, job))
        if pattern is not None:  # how the company's addresses look: that form first
            order = [pattern.form, *(f for f in order if f != pattern.form)]
            bounced_here.discard(pattern.form)
        taken = taken_by(user, job)
        while True:
            pick = finder.next_guess(
                person.full_name, mail.domain, order, tried=tried, bounced_here=bounced_here
            )
            if pick is None:
                return Result(message=NO_MORE.format(first=first, domain=mail.domain))
            form, email = pick
            if email not in taken:
                break
            tried.add(form)
        attempt = len(theirs) + 1
        basis = f"Guess {attempt}: {finder.LABELS[form]}{mail.domain}."
        if pattern is None:
            basis += f" Nothing public shows how {mail.domain}'s addresses look."
        elif pattern.form == form:
            basis += f" {describe(pattern, mail.domain)}."
        else:
            basis += f" {first}'s address didn't work in the form most there have."
        _save(
            user,
            job,
            email,
            source=EmailContact.Source.GUESS,
            full_name=person.full_name,
            position=person.job_title,
            basis=basis,
            candidate=person,
            form=form,
        )
    return Result(message=GUESSED.format(email=email, first=first))


def tell(
    user: User, job: Job, contact: EmailContact, outcome: str, now: datetime | None = None
) -> Result:
    """What happened after the user sent to this address: it bounced, it went through,
    or "" to undo. Counted for the address's form at its domain; one that went through
    can show the pattern, so everyone on the card without an address gets one."""
    when = now or timezone.now()
    domain = contact.email.rsplit("@", 1)[-1]
    first = first_name(contact.full_name) or "them"
    with transaction.atomic():
        # Read again under a lock: two clicks at once counted one bounce as two people's,
        # and two rule the form out for everyone (ruled_out).
        there = still_has(user.pk, job.pk) and locks.reread(contact, "outcome")
        if not there or contact.outcome == outcome:
            return Result()
        before = contact.outcome
        contact.outcome = outcome
        contact.outcome_at = when if outcome else None
        contact.save(update_fields=["outcome", "outcome_at"])
        if contact.form and contact.candidate_id is not None:
            # Each user counts once per form and outcome at a domain, so the counts say
            # how many people it went through or bounced for: one user marking several
            # guesses can't set or rule out a company's form for everyone (security
            # audit, 2026-12-09).
            mine = EmailContact.objects.filter(
                user=user,
                form=contact.form,
                email__iendswith=f"@{domain}",
                candidate__isnull=False,
            ).exclude(pk=contact.pk)
            if before and not mine.filter(outcome=before).exists():
                _count(domain, contact.form, before, -1, when)
            if outcome and not mine.filter(outcome=outcome).exists():
                _count(domain, contact.form, outcome, 1, when)
        mail = mail_for(job)
        given = None
        if outcome == EmailContact.Outcome.WENT and mail is not None and mail.domain == domain:
            given = _give(user, job, mail)
    if not outcome:
        return Result(message=UNDONE)
    if outcome == EmailContact.Outcome.BOUNCED:
        public = contact.source in (EmailContact.Source.PUBLIC, EmailContact.Source.INBOX)
        return Result(message=(BOUNCED_PUBLIC if public else BOUNCED).format(first=first))
    if given is not None and given.likely and given.pattern is not None and mail is not None:
        n = given.likely
        return Result(
            message=WENT_ALL.format(
                domain=domain,
                form=given.pattern.describe(domain),
                n=n,
                people="person" if n == 1 else "people",
            )
        )
    return Result(message=WENT.format(domain=domain))
