"""Checking addresses with the company's mail server, through Reoon (delta 2026-12-08).

- **Check** on a person's address: one check (a credit). The answer is kept on the
  address (Verified, Doesn't exist, or Can't be sure). When the server accepts every
  address (catch-all), that's kept on the company's domain, so nobody spends a credit
  there again. A likely address the server accepts confirms the company's form.
- **Ask the mail server** when the public pages gave no pattern: up to 3 forms of one
  person's name at once (first.last, first, flast). The form it accepts gives everyone
  on the card a likely address in that form.

Shortlist's Reoon key pays while the user's free checks today and Shortlist's checks
for the day (REOON_DAILY_CHECKS: Reoon's free plan gives 20) last; then the user's own
Reoon key (keys/own.py). Each run goes on the people-search ledger (`referrer_searches`,
provider reoon or reoon_own) with the credits it used and Reoon's answers, never the
address. Nothing is sent to anyone: the mail server is only asked whether the mailbox
exists.
"""

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from django.conf import settings
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.ops import provider_errors
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.referrers.ranking import first_name

from . import finder, reoon, services
from .models import CompanyMail, EmailContact

logger = logging.getLogger(__name__)

CHECKED = "email_check"  # a ReferrerSearch step kind: checks with a mail server
REOON = "reoon"
REOON_OWN = "reoon_own"  # on the user's own key: not on Shortlist's daily checks
FORMS = ("first.last", "first", "flast")  # the forms "Ask the mail server" tries
NONE = "none"  # CompanyMail.server_form: none of the forms tried existed

NOT_FOUND = "That address isn't on this job any more."
ALREADY = "This address was checked already."
TOO_MANY = services.TOO_MANY
DAILY = (
    "You've used today's free address checks. Add your own free Reoon key to keep going, "
    "or come back tomorrow."
)
NONE_TODAY = (
    "Shortlist's free address checks are used up for today. Add your own free Reoon key "
    "to keep going, or come back tomorrow."
)
NEEDS_KEY = "Checking addresses needs a free Reoon key. Add yours to start."
OWN_REFUSED = "Reoon didn't accept your key. Add it again to keep going."
OWN_USED_UP = "Your Reoon key's checks are used up for today. They come back tomorrow."
FAILED = "The mail server check didn't answer. Try again in a minute."
USED_OWN = "This check used your own Reoon key."

EXISTS = "{domain}'s mail server says {email} exists."
MISSING = "{domain}'s mail server says {email} doesn't exist. Don't send to it: it would bounce."
CATCH_ALL = "{domain}'s mail server accepts every address, so it can't tell whether {email} exists."
FULL = "{email} exists, but its inbox is full: an email would bounce for now."
UNSURE = "{domain}'s mail server didn't say whether {email} exists."
TRAP = "{email} looks like a spam trap. Don't send to it."
ROLE = "{email} is a shared inbox, not one person's."

NO_PATTERN_NEEDED = "Addresses at {domain} already have a known form."
NOBODY = "Nobody on the card without an address has a first and last name to try."
DOMAIN_CATCH_ALL = (
    "{domain}'s mail server accepts every address, so it can't tell which form is real. "
    "Write to these people on LinkedIn instead."
)
FORM_FOUND = (
    "{domain}'s mail server accepted {email}, so addresses there look like {form}. "
    "{n} {people} on the card now {have} a likely address in that form."
)
FORM_NONE = (
    "{domain}'s mail server didn't accept {first}'s address in any usual form "
    "({tried}). Write to these people on LinkedIn instead."
)
FORM_UNSURE = "{domain}'s mail server didn't answer for every form. Try again in a minute."
FORM_TRIED = (
    "{domain}'s mail server was asked already and accepted none of the usual forms. Write "
    "to these people on LinkedIn instead."
)


@dataclass(frozen=True)
class Cost:
    """What a check costs now, for the buttons: free on Shortlist's key (with how many
    are left today), on the user's own key, or neither (offer to add one)."""

    free: bool
    left: int | None  # free checks left today; None for admins
    own: bool
    key_url: str
    shortlist: bool = True  # Shortlist has a Reoon key (else only the user's own can check)

    @property
    def ready(self) -> bool:
        return self.free or self.own


def spent_today(now: datetime) -> int:
    """Credits Shortlist's Reoon key has used today (UTC)."""
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total = ReferrerSearch.objects.filter(provider=REOON, created_at__gte=day).aggregate(
        total=Sum("credits_used")
    )["total"]
    return int(total or 0)


def budget_left(now: datetime, need: int = 1) -> bool:
    return bool(settings.REOON_API_KEY) and (spent_today(now) + need <= settings.REOON_DAILY_CHECKS)


def key_url(job: Job) -> str:
    return own.key_url("reoon", reverse("job_detail", args=[job.id]) + "#referrers")


def cost(user: User, job: Job, need: int = 1, now: datetime | None = None) -> Cost:
    when = now or timezone.now()
    left = ratelimit.left(user, ratelimit.EMAIL_CHECKS, when)
    free = budget_left(when, need) and (left is None or left > 0)
    mine = own.has_own(user, ApiCredential.Provider.REOON)
    return Cost(free, left, mine, key_url(job), shortlist=bool(settings.REOON_API_KEY))


def _turn(user: User, need: int, now: datetime) -> own.Turn:
    return own.turn(
        user,
        ApiCredential.Provider.REOON,
        ratelimit.EMAIL_CHECKS,
        shortlist_key=settings.REOON_API_KEY,
        budget_left=budget_left(now, need),
        now=now,
    )


def _why(paid: own.Turn) -> str:
    if paid.why == own.DAILY:
        return DAILY
    return NONE_TODAY if settings.REOON_API_KEY else NEEDS_KEY


def _record(
    user: User, job: Job, domain: str, paid: own.Turn, statuses: list[str], *, credits: int
) -> None:
    ReferrerSearch.objects.create(
        user=user,
        job=job,
        company_domain=domain[:200],
        steps={"kind": CHECKED, "statuses": statuses},
        provider=REOON_OWN if paid.own else REOON,
        credits_used=credits,
    )


def _trouble(user: User, job: Job, domain: str, paid: own.Turn, kind: str, now: datetime) -> str:
    """After Reoon refused: on the user's own key, the key is set aside and they're
    told; on Shortlist's, it's recorded for the admins, and a used-up day stops
    Shortlist's checks until tomorrow."""
    if paid.own and paid.credential is not None:
        if kind == reoon.INVALID:
            own.refused(paid.credential)
            return OWN_REFUSED
        if kind == reoon.OUT_OF_CREDITS:
            own.used_up(paid.credential, now)
            return OWN_USED_UP
        return FAILED
    provider_errors.record(REOON, kind)
    if kind == reoon.OUT_OF_CREDITS:
        rest = max(settings.REOON_DAILY_CHECKS - spent_today(now), 0)
        _record(user, job, domain, paid, ["used_up"], credits=rest)
        return NONE_TODAY
    return FAILED


def _keep(contact: EmailContact, verdict: reoon.Verdict, now: datetime) -> None:
    if verdict.exists:
        contact.verification = EmailContact.Verification.VALID
    elif verdict.missing:
        contact.verification = EmailContact.Verification.INVALID
    else:
        contact.verification = EmailContact.Verification.RISKY
    contact.checked = verdict.status
    contact.checked_at = now
    contact.save(update_fields=["verification", "checked", "checked_at"])


def _form_of(contact: EmailContact) -> str:
    first, last = finder.name_parts(contact.full_name)
    forms = finder.fits(contact.email.split("@", 1)[0], first, last)
    return next((f for f in finder.FORMATS if f in forms), "")


def _learn(mail: CompanyMail, contact: EmailContact, verdict: reoon.Verdict) -> None:
    """What one check says about the whole domain."""
    if verdict.catch_all:
        if not mail.catch_all:
            mail.catch_all = True
            mail.save(update_fields=["catch_all"])
        return
    likely = contact.source == EmailContact.Source.LIKELY
    if verdict.exists and likely and mail.server_form in ("", NONE):
        form = _form_of(contact)
        if form:
            mail.server_form = form
            mail.save(update_fields=["server_form"])


def said(verdict: reoon.Verdict, email: str, domain: str) -> str:
    if verdict.catch_all:
        text = CATCH_ALL
    elif verdict.exists:
        text = EXISTS
    elif verdict.missing:
        text = MISSING
    else:
        text = {"inbox_full": FULL, "spamtrap": TRAP, "role_account": ROLE}.get(
            verdict.status, UNSURE
        )
    return text.format(domain=domain, email=email)


def check_address(
    user: User, job: Job, contact_id: UUID, now: datetime | None = None
) -> services.Result:
    """**Check** under an address: ask its mail server whether it exists."""
    when = now or timezone.now()
    contact = EmailContact.objects.filter(pk=contact_id, user=user, job=job).first()
    if contact is None:
        return services.Result(error=NOT_FOUND)
    if contact.checked:
        return services.Result(message=ALREADY)
    domain = contact.email.rsplit("@", 1)[-1]
    mail = CompanyMail.objects.filter(domain=domain).first()
    if mail is not None and mail.catch_all:
        verdict = reoon.Verdict(reoon.CATCH_ALL, catch_all=True)
        _keep(contact, verdict, when)  # known already: no credit spent
        return services.Result(message=said(verdict, contact.email, domain))
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return services.Result(error=TOO_MANY)
    paid = _turn(user, 1, when)
    if not paid.key:
        own.give_back(user, ratelimit.EMAIL_CHECKS, paid, when)
        return services.Result(error=_why(paid))
    try:
        verdict = reoon.verify(paid.key, contact.email)
    except reoon.ReoonError as exc:
        own.give_back(user, ratelimit.EMAIL_CHECKS, paid, when)
        return services.Result(error=_trouble(user, job, domain, paid, exc.kind, when))
    _record(user, job, domain, paid, [verdict.status], credits=1)
    _keep(contact, verdict, when)
    if mail is not None:
        _learn(mail, contact, verdict)
    text = said(verdict, contact.email, domain)
    if paid.own:
        text += f" {USED_OWN}"
    return services.Result(message=text)


# --- Asking how the company's addresses look ---


def _usable(person: ReferrerCandidate) -> bool:
    first, last = finder.name_parts(person.full_name)
    return len(first) >= 2 and len(last) >= 2


def format_to_try(user: User, job: Job, mail: CompanyMail | None) -> ReferrerCandidate | None:
    """Whose name "Ask the mail server" would try, if it makes sense: the company's
    addresses were looked at, it takes email, the public pages gave no pattern, its
    server wasn't asked already, and someone on the card has no address yet."""
    if mail is None or mail.mx is False or mail.catch_all or mail.server_form:
        return None
    if not services.fresh(mail):
        return None
    seen = services.seen_for(job, mail)
    if services.pattern_in(mail, seen, services.names_for(user, job)) is not None:
        return None
    people = referrers.shortlist(user, job).shown
    has = services.for_people(user, job, [c.id for c in people])
    return next((c for c in people if c.id not in has and _usable(c)), None)


def _verify_all(key: str, emails: list[str]) -> list[reoon.Verdict | reoon.ReoonError]:
    """Every form at once (Reoon allows 5). The threads only call Reoon."""

    def one(email: str) -> reoon.Verdict | reoon.ReoonError:
        try:
            return reoon.verify(key, email)
        except reoon.ReoonError as exc:
            return exc

    workers = max(1, min(len(emails), reoon.AT_ONCE))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(contextvars.copy_context().run, one, e) for e in emails]
        return [f.result() for f in futures]


def check_format(user: User, job: Job, now: datetime | None = None) -> services.Result:
    """**Ask the mail server** on the referrers card: try the usual forms of one
    person's name; the one it accepts gives everyone on the card a likely address."""
    when = now or timezone.now()
    mail = services.mail_for(job)
    if mail is None:
        return services.Result(error=services.LOOK_FIRST)
    if mail.mx is False:
        return services.Result(error=services.NO_MAIL.format(domain=mail.domain))
    if mail.catch_all:
        return services.Result(message=DOMAIN_CATCH_ALL.format(domain=mail.domain))
    if mail.server_form == NONE:
        return services.Result(message=FORM_TRIED.format(domain=mail.domain))
    seen = services.seen_for(job, mail)
    if mail.server_form or services.pattern_in(mail, seen, services.names_for(user, job)):
        return services.Result(message=NO_PATTERN_NEEDED.format(domain=mail.domain))
    person = format_to_try(user, job, mail)
    if person is None:
        return services.Result(message=NOBODY)
    first = first_name(person.full_name) or person.full_name
    tries = [(f, finder.Pattern(f, 0, 0).address(person.full_name, mail.domain)) for f in FORMS]
    tries = [(f, e) for f, e in tries if e]
    if not ratelimit.hit(user, ratelimit.EMAIL_LOOKUPS, when):
        return services.Result(error=TOO_MANY)
    paid = _turn(user, len(tries), when)
    if not paid.key:
        own.give_back(user, ratelimit.EMAIL_CHECKS, paid, when)
        return services.Result(error=_why(paid))
    answers = _verify_all(paid.key, [e for _, e in tries])
    verdicts = [a for a in answers if isinstance(a, reoon.Verdict)]
    if not verdicts:
        own.give_back(user, ratelimit.EMAIL_CHECKS, paid, when)
        kind = next(a.kind for a in answers if isinstance(a, reoon.ReoonError))
        return services.Result(error=_trouble(user, job, mail.domain, paid, kind, when))
    _record(user, job, mail.domain, paid, [v.status for v in verdicts], credits=len(verdicts))
    logger.info(
        "reoon format tried=%d answered=%d accepted=%d",
        len(tries),
        len(verdicts),
        sum(1 for v in verdicts if v.exists),
    )
    if any(v.catch_all for v in verdicts):
        mail.catch_all = True
        mail.save(update_fields=["catch_all"])
        text = DOMAIN_CATCH_ALL.format(domain=mail.domain)
    else:
        found = next(
            (
                (form, email, answer)
                for (form, email), answer in zip(tries, answers, strict=True)
                if isinstance(answer, reoon.Verdict) and answer.exists
            ),
            None,
        )
        if found is not None:
            form, email, verdict = found
            mail.server_form = form
            mail.save(update_fields=["server_form"])
            given = services.give(user, job, mail)
            checked = EmailContact.objects.filter(user=user, job=job, email=email).first()
            if checked is not None:
                _keep(checked, verdict, when)
            n = given.likely
            text = FORM_FOUND.format(
                domain=mail.domain,
                email=email,
                form=finder.LABELS[form] + mail.domain,
                n=n,
                people="person" if n == 1 else "people",
                have="has" if n == 1 else "have",
            )
        elif len(verdicts) < len(tries):
            text = FORM_UNSURE.format(domain=mail.domain)
        else:
            mail.server_form = NONE
            mail.save(update_fields=["server_form"])
            tried = ", ".join(e for _, e in tries)
            text = FORM_NONE.format(domain=mail.domain, first=first, tried=tried)
    if paid.own:
        text += f" {USED_OWN}"
    return services.Result(message=text)
