"""Finding referrers for one job (spec 3.9, delta 2026-12-08).

With the user's own PDL key:
1. Resolve the company (and the user's college) with PDL's free cleaners, once; the
   results are saved on the job and the profile.
2. Run the cascade: never more than 5 credits, never more than the credits left.
3. Save who was found, count the credits, and note what PDL said is left.

Without one, Shortlist's own Exa key searches public profiles: five searches at once
(alumni, the same role, founders and managers, recruiters, anyone there), everyone kept
whose record says they work at the company now, ranked like the cascade. Each user gets
a few searches a day, and all of them stay inside a monthly budget.

The card shows the best 20, 10 a page, taking turns between its headings so each page
mixes alumni, the same role, recruiters and leaders (delta 2026-12-08). Everyone else
found is kept in reserve: when someone is marked as having left, the next one moves up
for free. A search adds people and never takes anyone away.

Searches for one (user, job) are serialised with a transaction-level advisory lock, so
a double click can't spend credits twice.
"""

import contextlib
import contextvars
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.ops import provider_errors
from shortlist.profiles.models import Profile, ProfileEntry
from shortlist.profiles.services import get_profile

from . import cascade, exa, links, pdl, people, ranking, roles
from . import query as q
from .models import ReferrerCandidate, ReferrerSearch

PROVIDER = ApiCredential.Provider.PDL
MONTHLY_CREDITS = 100  # PDL's free plan: up to 100 people a month (spec 2)

NO_KEY = "Add your free PDL key first."
NO_COMPANY = "This job has no company name, so we can't look people up."
UNKNOWN_COMPANY = "PDL doesn't know {company}, so we can't look its people up."
NO_WEBSITE = "PDL knows {company} but not its website, so we can't look its people up."
ALREADY_RUNNING = "A search for this job is already running. Give it a few seconds."
TOO_MANY = "That's a lot of searches in one minute. Try again in a minute."
NOTHING_FOUND = "PDL found nobody at {company} who matches."
NOT_LEFT = "Mark them as having left the company first."
UNNAMED = "Name not shown"  # PDL gave no name

EXA = "exa"
EXA_OWN = "exa_own"  # a search on the user's own Exa key: not on Shortlist's budget
EXA_DAILY = (
    "You've used today's free people searches. Add your own free Exa key to keep going, "
    "or come back tomorrow; the free LinkedIn links below still work."
)
EXA_MONTH = (
    "Shortlist's free people searches are used up for this month. Add your own free Exa "
    "key to keep going; the free LinkedIn links below still work."
)
EXA_OWN_REFUSED = "Exa didn't accept your key. Add it again to keep going."
EXA_OWN_USED_UP = "Your Exa key's free credit is used up for this month. It comes back on the 1st."
EXA_USED_OWN = "This search used your own Exa key."
EXA_NOTHING = "We found nobody at {company} whose public profile says they work there now."
EXA_NOTHING_NEW = "We found nobody new at {company}."
EXA_PARTLY = "Some searches didn't answer, so try Find more people later."
# What a search costs when Exa's answer doesn't say: "auto" up to 10 results, then
# each result past 10, and each page of highlights (exa.ai/pricing, December 2026).
EXA_SEARCH_USD = 0.007
EXA_EXTRA_RESULT_USD = 0.001
EXA_HIGHLIGHT_USD = 0.001

SHOWN = 20  # people on the card, 10 a page
PAGE_SIZE = 10
# Whose turn it is, heading by heading, so each page mixes them. A heading that has
# run out is skipped.
DRAFT = (
    ranking.ALUMNI_GROUP,
    ranking.SAME_ROLE_GROUP,
    ranking.HR_GROUP,
    ranking.ALUMNI_GROUP,
    ranking.SAME_ROLE_GROUP,
    ranking.LEADERS_GROUP,
    ranking.SAME_ROLE_GROUP,
    ranking.OTHERS_GROUP,
)

SETTABLE = (
    ReferrerCandidate.Status.SHOWN,
    ReferrerCandidate.Status.REQUEST_SENT,
    ReferrerCandidate.Status.ACCEPTED,
    ReferrerCandidate.Status.LEFT,
)


@dataclass
class Result:
    message: str = ""
    error: str = ""
    new: list[ReferrerCandidate] = field(default_factory=list)


# --- The key ---


def credential(user: User) -> ApiCredential | None:
    return keys.get(user, PROVIDER)


def usable(cred: ApiCredential | None) -> bool:
    return cred is not None and cred.status != ApiCredential.Status.INVALID


def credits_left(cred: ApiCredential, now: datetime | None = None) -> int:
    return keys.credits_left(cred, monthly=MONTHLY_CREDITS, now=now or timezone.now())


def _after_error(cred: ApiCredential, exc: pdl.PDLError, now: datetime) -> None:
    if exc.kind == pdl.INVALID:
        keys.mark(cred, ApiCredential.Status.INVALID)
    elif exc.kind == pdl.OUT_OF_CREDITS:
        keys.mark(cred, ApiCredential.Status.QUOTA_EXHAUSTED)
        keys.record_use(cred, credits_left=0, now=now)


# --- Company and college (free cleaners) ---


def _linkedin_page(url: str, kind: str) -> str:
    """PDL's "linkedin.com/company/razorpay" → a full URL, or "" if it's something else."""
    text = (url or "").strip().removeprefix("https://").removeprefix("http://")
    text = text.removeprefix("www.")
    if not text.startswith(f"linkedin.com/{kind}/") or " " in text:
        return ""
    return f"https://www.{text}"[:500]


def resolve_company(job: Job, key: str) -> tuple[str, str]:
    """The company's website as PDL stores it (saved on the job after the first lookup),
    or "" and why not."""
    if job.company_domain:
        return job.company_domain, ""
    name = job.display_company
    if not name:
        return "", NO_COMPANY
    company = pdl.clean_company(key, name=name)
    if company is None:
        return "", UNKNOWN_COMPANY.format(company=name)
    if not company.domain:
        return "", NO_WEBSITE.format(company=name)
    job.company_domain = company.domain[:200]
    job.company_linkedin_url = _linkedin_page(company.linkedin_url, "company")
    Job.objects.filter(pk=job.pk).update(
        company_domain=job.company_domain, company_linkedin_url=job.company_linkedin_url
    )
    return job.company_domain, ""


def resolve_college(profile: Profile, key: str) -> None:
    """The user's college as PDL names it, for the alumni step and link. Once."""
    if profile.college_canonical or not profile.college_name:
        return
    school = pdl.clean_school(key, name=profile.college_name)
    if school is None or not school.name:
        return
    profile.college_canonical = school.name[:200]
    profile.college_linkedin_url = _linkedin_page(school.linkedin_url, "school")
    Profile.objects.filter(pk=profile.pk).update(
        college_canonical=profile.college_canonical,
        college_linkedin_url=profile.college_linkedin_url,
    )


def after_key_added(user: User, key: str) -> None:
    """Spec 3.9: look the college up when the PDL key is first added. A failure here
    is fine: the search tries again."""
    with contextlib.suppress(pdl.PDLError):
        resolve_college(get_profile(user), key)


# --- Who's on the card ---


def job_city(job: Job) -> str:
    parsed = job.parsed or {}
    return links.city_of(str(parsed.get("location") or job.location_raw or ""))


def job_role(job: Job) -> roles.RoleTarget | None:
    return roles.for_category(str((job.parsed or {}).get("role_category") or ""))


def latest_find(user: User, job: Job) -> ReferrerSearch | None:
    return (
        ReferrerSearch.objects.filter(user=user, job=job, steps__kind=ReferrerSearch.Kind.FIND)
        .order_by("-created_at")
        .first()
    )


def _order(c: ReferrerCandidate) -> tuple[Any, ...]:
    left = c.status == ReferrerCandidate.Status.LEFT
    key = ranking.sort_key(
        c.bucket, c.job_start_date, c.job_last_verified, c.role, tuple(c.title_levels)
    )
    return (left, *key)


def visible(user: User, job: Job) -> list[ReferrerCandidate]:
    """Everyone found for this job, from every search: finding more only adds people.
    People who left go last."""
    rows = ReferrerCandidate.objects.filter(user=user, job=job).order_by("created_at", "rank", "id")
    return sorted(rows, key=_order)


def group(c: ReferrerCandidate) -> int:
    return ranking.group_of(alumni=c.alumni, bucket=c.bucket, role=c.role, levels=c.title_levels)


def draft(people: list[ReferrerCandidate]) -> list[ReferrerCandidate]:
    """`people` (ranked) in the card's order: the headings take turns, as in DRAFT."""
    queues: dict[int, deque[ReferrerCandidate]] = {}
    for c in people:
        queues.setdefault(group(c), deque()).append(c)
    out: list[ReferrerCandidate] = []
    while any(queues.values()):
        for g in DRAFT:
            queue = queues.get(g)
            if queue:
                out.append(queue.popleft())
    return out


@dataclass(frozen=True)
class Listing:
    shown: list[ReferrerCandidate]  # the best 20, in the card's order
    left: list[ReferrerCandidate]  # marked as having left the company
    reserve: int  # found but not shown: they move up when someone leaves


def shortlist(user: User, job: Job) -> Listing:
    """Who the card shows. Anyone the user is working with (request sent, accepted)
    stays on it even if better people turn up later."""
    everyone = visible(user, job)
    left = [c for c in everyone if c.status == ReferrerCandidate.Status.LEFT]
    order = draft([c for c in everyone if c.status != ReferrerCandidate.Status.LEFT])
    shown = order[:SHOWN]
    shown += [c for c in order[SHOWN:] if c.status != ReferrerCandidate.Status.SHOWN]
    return Listing(shown, left, reserve=len(order) - len(shown))


# --- Searching ---


def _candidate(
    item: cascade.Found, search: ReferrerSearch, t: q.Target, labels: dict[str, str]
) -> ReferrerCandidate:
    f, person = item.facts, item.person
    return ReferrerCandidate(
        search=search,
        user_id=search.user_id,
        job_id=search.job_id,
        provider_person_id=f.id[:100],
        full_name=ranking.words_title(str(person.get("full_name") or ""))[:200] or UNNAMED,
        job_title=ranking.words_title(str(person.get("job_title") or ""))[:200],
        title_levels=[level for level in f.levels if level in roles.PDL_LEVELS][:5],
        role=(f.sub_role or f.role)[:60],
        company_domain=pdl.domain_of(str(person.get("job_company_website") or ""))[:200],
        job_start_date=f.start,
        job_last_verified=f.verified,
        alumni=f.alumni,
        linkedin_url=ranking.linkedin_profile(person.get("linkedin_url")),
        bucket=item.bucket,
        reasons=[r[:80] for r in ranking.reasons(f, item.bucket, t, **labels)],
    )


def _summary(found: int, slots: int, used: int, left: int, company: str) -> str:
    spent = f"Used {used} credit{'s' if used != 1 else ''}; {left} left this month."
    if found == 0:
        return f"{NOTHING_FOUND.format(company=company)} {spent}"
    if found < slots:
        people = "person" if found == 1 else "people"
        return f"PDL found only {found} {people} at {company} who match. {spent}"
    return f"Found {found} {'person' if found == 1 else 'people'} at {company}. {spent}"


def find(
    user: User,
    job: Job,
    *,
    slots: int = q.SLOTS,
    kind: str = ReferrerSearch.Kind.FIND,
    fetch: cascade.Fetch | None = None,
    search: "ExaSearch | None" = None,
) -> Result:
    """Run a search and save who it finds. `kind` is "find" (the first search, or "Find
    more people") or "replace" (1 person for someone who left). With the user's own PDL
    key (it comes first) a find is `slots` people, as each one costs a credit; with
    Shortlist's Exa key, everyone the searches turn up who works there now."""
    if usable(credential(user)) or not exa_ready(user):
        return _find_pdl(user, job, slots=slots, kind=kind, fetch=fetch)
    return _find_exa(user, job, slots=slots, kind=kind, search=search or exa.search)


def _alumni_on_card(user: User, job: Job) -> int:
    return sum(
        1
        for c in visible(user, job)
        if c.bucket == q.ALUMNI and c.status != ReferrerCandidate.Status.LEFT
    )


def _find_pdl(
    user: User,
    job: Job,
    *,
    slots: int,
    kind: str,
    fetch: cascade.Fetch | None,
) -> Result:
    now = timezone.now()
    cred = credential(user)
    if cred is None or not usable(cred):
        return Result(error=NO_KEY)
    company = job.display_company
    if not company:
        return Result(error=NO_COMPANY)
    if not ratelimit.hit(user, ratelimit.REFERRER_SEARCHES, now):
        return Result(error=TOO_MANY)
    left = credits_left(cred, now)
    if left <= 0:
        return Result(error=pdl.MESSAGES[pdl.OUT_OF_CREDITS])
    key = keys.reveal(cred)
    with transaction.atomic():
        if not locks.try_xact_lock("referrers", user.pk, job.pk):
            return Result(error=ALREADY_RUNNING)
        profile = get_profile(user)
        try:
            domain, why_not = resolve_company(job, key)
            resolve_college(profile, key)
        except pdl.PDLError as exc:
            _after_error(cred, exc, now)
            return Result(error=exc.message)
        if not domain:
            return Result(error=why_not)
        t = q.Target(
            domain=domain,
            today=timezone.localdate(now),
            school=profile.college_canonical.strip().lower(),
            role=job_role(job),
            city=job_city(job).lower(),
        )
        shown = set(
            ReferrerCandidate.objects.filter(user=user, job=job).values_list(
                "provider_person_id", flat=True
            )
        )
        alumni_taken = _alumni_on_card(user, job) if kind == ReferrerSearch.Kind.REPLACE else 0
        outcome = cascade.run(
            t,
            fetch or (lambda body, size: pdl.search(key, body, size)),
            slots=slots,
            alumni_taken=alumni_taken,
            exclude=shown,
            budget=left,
        )
        stopped = "error" if outcome.error else ("slow" if outcome.stopped_early else "")
        search = ReferrerSearch.objects.create(
            user=user,
            job=job,
            company_domain=domain,
            steps={"kind": kind, "slots": slots, "steps": outcome.steps, "stopped": stopped},
            credits_used=outcome.credits_used,
        )
        labels = {"company": company, "college": profile.college_name, "city": job_city(job)}
        rows = [_candidate(item, search, t, labels) for item in outcome.found]
        rows.sort(key=_order)
        for n, row in enumerate(rows):
            row.rank = n
        ReferrerCandidate.objects.bulk_create(rows)
        keys.add_usage(user.pk, PROVIDER, outcome.credits_used, now)
        keys.record_use(cred, credits_left=outcome.credits_left, now=now)
        if outcome.error:
            _after_error(cred, outcome.error, now)
    message = _summary(len(rows), slots, outcome.credits_used, credits_left(cred, now), company)
    if outcome.error:
        return Result(message=message if rows else "", error=outcome.error.message, new=rows)
    if outcome.stopped_early:
        message += " PDL was slow, so we stopped early."
    return Result(message=message, new=rows)


# --- Searching with Shortlist's Exa key ---

ExaSearch = Callable[..., exa.SearchResult]


def source(user: User) -> str:
    """Who finds people for this user: "pdl" (their own key), "exa" (Shortlist's key,
    then their own Exa key) or "" (nobody: the card shows samples and the free links)."""
    if usable(credential(user)):
        return str(PROVIDER)
    return EXA if exa_ready(user) else ""


def exa_ready(user: User | None = None) -> bool:
    """Whether Exa can search: Shortlist has a key, or the user saved their own."""
    if settings.EXA_API_KEY:
        return True
    return user is not None and own.has_own(user, ApiCredential.Provider.EXA)


def exa_turn(user: User, limit: ratelimit.Limit, now: datetime) -> own.Turn:
    """Shortlist's Exa key while the user's free share of `limit` and the monthly budget
    last, then the user's own key (delta 2026-12-08)."""
    return own.turn(
        user,
        ApiCredential.Provider.EXA,
        limit,
        shortlist_key=settings.EXA_API_KEY,
        budget_left=exa_budget_left(now),
        now=now,
    )


def exa_trouble(paid: own.Turn, kinds: Sequence[str], now: datetime) -> str:
    """After Exa refused a search: on the user's own key, what to tell them (and the key
    is set aside); on Shortlist's, it's recorded for the admins and "" is returned."""
    if not paid.own or paid.credential is None:
        for kind in kinds:
            provider_errors.record(EXA, kind)
        return ""
    if exa.INVALID in kinds:
        own.refused(paid.credential)
        return EXA_OWN_REFUSED
    if exa.OUT_OF_CREDITS in kinds:
        own.used_up(paid.credential, now)
        return EXA_OWN_USED_UP
    return ""


def exa_ledger(paid: own.Turn) -> str:
    """The ledger row's provider: only Shortlist's own searches count against its budget."""
    return EXA_OWN if paid.own else EXA


def exa_left_today(user: User, now: datetime | None = None) -> int | None:
    """Free people searches left today; None for admins (no limit)."""
    return ratelimit.left(user, ratelimit.EXA_PEOPLE, now)


def exa_spent_micros(now: datetime) -> int:
    """What Shortlist's Exa key has spent this calendar month (UTC), in $0.000001. Searches
    on users' own keys are recorded as EXA_OWN, so they don't count."""
    month = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = ReferrerSearch.objects.filter(provider=EXA, created_at__gte=month).aggregate(
        total=Sum("cost_usd_micros")
    )["total"]
    return int(total or 0)


def exa_budget_left(now: datetime) -> bool:
    return exa_spent_micros(now) < settings.EXA_MONTHLY_BUDGET_USD * 1_000_000


@dataclass(frozen=True)
class Ask:
    step: str
    query: str
    highlight: str = ""  # passages to return: where someone studied


def exa_asks(company: str, college: str, role: roles.RoleTarget | None, city: str) -> list[Ask]:
    """The searches for one job, run at once. Only the company, the role, the city and
    the user's college's name are sent: nothing else about the user."""
    asks = []
    if college:
        asks.append(
            Ask(
                q.ALUMNI,
                f"people who work at {company} and studied at {college}",
                highlight=f"studied at {college}",
            )
        )
    if role:
        asks.append(Ask(q.SAME_ROLE, f"{role.words}s working at {company}"))
    engineering = role is None or role.role == roles.ENGINEERING
    leaders = (
        "founders, engineering managers and tech leads" if engineering else "founders and leaders"
    )
    asks.append(Ask("leaders", f"{leaders} at {company}"))
    where = f" in {city}" if city else ""
    asks.append(Ask(q.HR_CITY, f"recruiters and talent acquisition at {company}{where}"))
    asks.append(Ask("anyone", f"people who work at {company}{where}"))
    return asks


def _ask_cost(ask: Ask, answer: exa.SearchResult, size: int) -> float:
    if answer.cost_usd > 0:
        return answer.cost_usd
    pages = len(answer.results) if ask.highlight else 0
    return EXA_SEARCH_USD + max(0, size - 10) * EXA_EXTRA_RESULT_USD + pages * EXA_HIGHLIGHT_USD


def _run_asks(
    asks: list[Ask], size: int, search: ExaSearch, key: str
) -> list[tuple[Ask, exa.SearchResult | exa.ExaError]]:
    """Every search at once (Exa allows 10 a second on the free plan). The threads only
    call Exa; anything touching the database happens back here."""

    def one(ask: Ask) -> exa.SearchResult | exa.ExaError:
        try:
            return search(key, ask.query, num_results=size, highlight=ask.highlight)
        except exa.ExaError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=len(asks)) as pool:
        futures = [pool.submit(contextvars.copy_context().run, one, ask) for ask in asks]
        return [(ask, future.result()) for ask, future in zip(asks, futures, strict=True)]


def _my_companies(user: User) -> list[str]:
    orgs = ProfileEntry.objects.filter(
        user=user, kind=ProfileEntry.Kind.EXPERIENCE, archived_at__isnull=True
    ).values_list("org", flat=True)
    return [o for o in dict.fromkeys(o.strip() for o in orgs) if o]


def _web_url(url: str) -> str:
    text = url.strip()
    return text[:500] if text.startswith(("https://", "http://")) and len(text) <= 500 else ""


def _exa_summary(
    found: int, slots: int | None, company: str, left: int | None, *, again: bool
) -> str:
    who = "person" if found == 1 else "people"
    if found == 0:
        text = (EXA_NOTHING_NEW if again else EXA_NOTHING).format(company=company)
    elif slots is not None and found < slots:
        text = (
            f"Found only {found} {who} at {company} whose public profile says they work there now."
        )
    elif found > SHOWN and not again:
        text = f"Found {found} people at {company}. Here are the best {SHOWN}, {PAGE_SIZE} a page."
    else:
        text = f"Found {found} {'more ' if again else ''}{who} at {company}."
    if left is not None:
        text += f" {left} free search{'es' if left != 1 else ''} left today."
    return text


def _find_exa(user: User, job: Job, *, slots: int, kind: str, search: ExaSearch) -> Result:
    now = timezone.now()
    company = job.display_company
    if not company:
        return Result(error=NO_COMPANY)
    if not ratelimit.hit(user, ratelimit.REFERRER_SEARCHES, now):
        return Result(error=TOO_MANY)
    paid = exa_turn(user, ratelimit.EXA_PEOPLE, now)
    if not paid.key:
        return Result(error=EXA_DAILY if paid.why == own.DAILY else EXA_MONTH)
    with transaction.atomic():
        if not locks.try_xact_lock("referrers", user.pk, job.pk):
            own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)
            return Result(error=ALREADY_RUNNING)
        profile = get_profile(user)
        role, city = job_role(job), job_city(job)
        t = q.Target(
            domain=job.company_domain, today=timezone.localdate(now), role=role, city=city.lower()
        )
        before = ReferrerCandidate.objects.filter(user=user, job=job)
        seen_ids = set(before.values_list("provider_person_id", flat=True))
        seen_names = {n.casefold() for n in before.values_list("full_name", flat=True)}
        again = bool(seen_ids)
        size = 20 if again else 10  # "Find more people" looks further down the results
        asks = exa_asks(company, profile.college_name.strip()[:200], role, city)
        answers = _run_asks(asks, size, search, paid.key)
        errors = [a for _, a in answers if isinstance(a, exa.ExaError)]
        trouble = exa_trouble(paid, [e.kind for e in errors], now)
        if len(errors) == len(answers):
            own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)
            return Result(error=trouble or errors[0].message)

        target = people.Company.of(company, job.company_domain)
        college = people.College.of(profile.college_name, profile.college_canonical)
        found: list[tuple[people.Person, q.Facts]] = []
        steps: list[dict[str, Any]] = []
        cost = 0.0
        for ask, answer in answers:
            if isinstance(answer, exa.ExaError):
                steps.append({"step": ask.step, "error": answer.kind})
                continue
            cost += _ask_cost(ask, answer, size)
            kept = 0
            for result in answer.results:
                person = people.parse(result, target)
                if person is None or person.id in seen_ids or person.name.casefold() in seen_names:
                    continue
                seen_ids.add(person.id)
                seen_names.add(person.name.casefold())
                found.append((person, people.facts(person, t, college)))
                kept += 1
            steps.append(
                {"step": ask.step, "size": size, "returned": len(answer.results), "kept": kept}
            )

        # A find keeps everyone who works there now; a Replace, the best one.
        limit = None if kind == ReferrerSearch.Kind.FIND else slots
        picks = people.choose(found, t, slots=limit)
        search_row = ReferrerSearch.objects.create(
            user=user,
            job=job,
            company_domain=job.company_domain[:200],
            steps={
                "kind": kind,
                "slots": limit,
                "steps": steps,
                "stopped": "error" if errors else "",
            },
            provider=exa_ledger(paid),
            cost_usd_micros=round(cost * 1_000_000),
        )
        mine = _my_companies(user)
        rows = []
        for pick in picks:
            f, person = pick.facts, pick.person
            tags = ranking.reasons(
                f, pick.bucket, t, company=company, college=profile.college_name, city=city
            )
            together = people.worked_together(person, mine)
            if together:
                tags.append(f"Also worked at {together}")
            linkedin = ranking.linkedin_profile(person.url)
            rows.append(
                ReferrerCandidate(
                    search=search_row,
                    user=user,
                    job=job,
                    provider=EXA,
                    provider_person_id=person.id[:100],
                    full_name=person.name[:200] or UNNAMED,
                    job_title=ranking.words_title(person.title)[:200],
                    title_levels=[lv for lv in f.levels if lv in roles.PDL_LEVELS][:5],
                    role=(f.sub_role or f.role)[:60],
                    company_domain=job.company_domain[:200],
                    job_start_date=f.start,
                    alumni=f.alumni,
                    linkedin_url=linkedin,
                    profile_url="" if linkedin else _web_url(person.url),
                    bucket=pick.bucket,
                    reasons=[r[:80] for r in tags],
                )
            )
        rows.sort(key=_order)
        for n, row in enumerate(rows):
            row.rank = n
        ReferrerCandidate.objects.bulk_create(rows)
    left = None if paid.own else exa_left_today(user, now)
    message = _exa_summary(len(rows), limit, company, left, again=again)
    if paid.own:
        message += f" {EXA_USED_OWN}"
    if errors:
        message += f" {trouble or EXA_PARTLY}"
    return Result(message=message, new=rows)


def replace(user: User, job: Job, candidate: ReferrerCandidate) -> Result:
    if candidate.status != ReferrerCandidate.Status.LEFT:
        return Result(error=NOT_LEFT)
    return find(user, job, slots=1, kind=ReferrerSearch.Kind.REPLACE)


def set_status(candidate: ReferrerCandidate, status: str) -> bool:
    if status not in SETTABLE:
        return False
    candidate.status = status
    candidate.status_changed_at = timezone.now()
    candidate.save(update_fields=["status", "status_changed_at"])
    return True
