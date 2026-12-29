# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Finding referrers for one job (spec 3.9, delta 2026-12-08).

Exa searches public profiles: five searches at once (alumni, the same role, founders and
managers, recruiters, anyone there), and everyone is kept whose record says they work at
the company now. Shortlist's own Exa key pays while the user's few free searches a day
and its monthly budget last; then the user's own Exa key, if they saved one.

The card shows the best 20, 10 a page, taking turns between its headings so each page
mixes alumni, the same role, recruiters and leaders (delta 2026-12-08). Everyone else
found is kept in reserve: when someone is marked as having left, the next one moves up
for free. A search adds people and never takes anyone away.

Searches for one (user, job) are serialised with a transaction-level advisory lock, so
a double click can't search twice.
"""

import contextvars
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit, request_cache
from shortlist.emails import domains
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import Job
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.ops import provider_errors
from shortlist.profiles.models import ProfileEntry
from shortlist.profiles.services import get_profile

from . import exa, links, people, ranking, roles
from . import query as q
from .models import ReferrerCandidate, ReferrerSearch

NO_SEARCH = "Add your free Exa key to find people at this company."
NO_COMPANY = "This job has no company name, so we can't look people up."
ALREADY_RUNNING = "A search for this job is already running. Give it a few seconds."
TOO_MANY = "That's a lot of searches in one minute. Try again in a minute."
UNNAMED = "Name not shown"  # the record gave no name
LINKEDIN_URL_MAX = 300  # ReferrerCandidate.linkedin_url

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
EXA_TODAY = (
    "Shortlist's free people searches are used up for today: they come back tomorrow. "
    "Add your own free Exa key to keep going now; the free LinkedIn links below still work."
)
EXA_OWN_REFUSED = "Exa didn't accept your key. Add it again to keep going."
EXA_OWN_USED_UP = "Your Exa key's free credit is used up for this month. It comes back on the 1st."
EXA_USED_OWN = "This search used your own Exa key."
# When nobody turns up, the card says what was looked at (delta 2026-12-09).
EXA_NOTHING = (
    "Exa's index of public profiles has nobody at {company} yet. That's common for new "
    "or small companies."
)
EXA_NONE_NOW = (
    "Exa returned {profiles} for {company}, but none says they work there now, so we "
    "listed nobody we couldn't stand behind."
)
EXA_TRY_LINKEDIN = (
    "Try the free LinkedIn searches below: sign in to LinkedIn in this browser first, "
    "or LinkedIn shows a sign-in page instead of people."
)
EXA_NOT_COUNTED = "This search didn't count."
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
    key = ranking.sort_key(c.bucket, c.job_start_date, c.role, tuple(c.title_levels))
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


def find(user: User, job: Job, *, search: "ExaSearch | None" = None) -> Result:
    """Find people (or, with a search already done, more of them: "Find more people")
    and save everyone who works there now."""
    if not exa_ready(user):
        return Result(error=NO_SEARCH)
    return _find_exa(user, job, search=search or exa.search)


# --- Searching with Shortlist's Exa key ---

ExaSearch = Callable[..., exa.SearchResult]


def source(user: User) -> str:
    """Who finds people for this user: "exa" (Shortlist's key, then their own Exa key)
    or "" (nobody: the card shows samples and the free links)."""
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


# Shortlist's monthly Exa budget is shared out day by day (delta 2026-12-09): a few busy
# users could spend it in two weeks, and then nobody had free searches until the 1st.
# Each day may spend twice its share of what's left, so a busy day isn't cut short and
# the budget still lasts the month.
EXA_PACE = 2
MONTH_SPENT = "month"
TODAY_SPENT = "today"


def exa_spent(now: datetime) -> tuple[int, int]:
    """What Shortlist's Exa key has spent this calendar month and this day (UTC), in
    $0.000001, in one query."""
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)

    def read() -> tuple[int, int]:
        totals = ReferrerSearch.objects.filter(provider=EXA, created_at__gte=month).aggregate(
            month=Sum("cost_usd_micros"),
            today=Sum("cost_usd_micros", filter=Q(created_at__gte=day)),
        )
        return int(totals["month"] or 0), int(totals["today"] or 0)

    # Once per request (the people card's cost line and its email search both ask);
    # every new search row forgets it, and so does a new day.
    seen_day, spent = request_cache.get_or_make(_SPENT, lambda: (day, read()))
    if seen_day != day:
        request_cache.forget(_SPENT)
        spent = request_cache.get_or_make(_SPENT, lambda: (day, read()))[1]
    return spent


_SPENT = ("exa_spent",)


def forget_exa_spent() -> None:
    """After a search row is written: the budget is read again."""
    request_cache.forget(_SPENT)


def exa_spent_out(now: datetime) -> str:
    """ "" while Shortlist's Exa key may search; MONTH_SPENT once the month's budget is
    spent; TODAY_SPENT once today's share of what's left is."""
    budget = settings.EXA_MONTHLY_BUDGET_USD * 1_000_000
    month, today = exa_spent(now)
    if month >= budget:
        return MONTH_SPENT
    day = now.astimezone(UTC).date()
    next_month = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_left = (next_month - day).days  # today included
    share = EXA_PACE * (budget - (month - today)) / days_left
    return TODAY_SPENT if today >= share else ""


def exa_budget_left(now: datetime) -> bool:
    return not exa_spent_out(now)


def exa_spent_message(now: datetime, *, month: str, today: str) -> str:
    """`month` or `today`, as what's spent says."""
    return month if exa_spent_out(now) == MONTH_SPENT else today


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
    found: int,
    company: str,
    left: int | None,
    *,
    again: bool,
    profiles: int = 0,
    not_counted: bool = False,
) -> str:
    """What the search found. When it found nobody, what Exa returned, and what to try."""
    who = "person" if found == 1 else "people"
    if found == 0 and again:
        text = EXA_NOTHING_NEW.format(company=company)
    elif found == 0:
        nobody = EXA_NONE_NOW if profiles else EXA_NOTHING
        returned = f"{profiles} public profile{'s' if profiles != 1 else ''}"
        text = f"{nobody.format(company=company, profiles=returned)} {EXA_TRY_LINKEDIN}"
        if not_counted:
            text += f" {EXA_NOT_COUNTED}"
    elif found > SHOWN and not again:
        text = f"Found {found} people at {company}. Here are the best {SHOWN}, {PAGE_SIZE} a page."
    else:
        text = f"Found {found} {'more ' if again else ''}{who} at {company}."
    if left is not None:
        text += f" {left} free search{'es' if left != 1 else ''} left today."
    return text


def _find_exa(user: User, job: Job, *, search: ExaSearch) -> Result:
    now = timezone.now()
    company = job.display_company
    if not company:
        return Result(error=NO_COMPANY)
    if not ratelimit.hit(user, ratelimit.REFERRER_SEARCHES, now):
        return Result(error=TOO_MANY)
    paid = exa_turn(user, ratelimit.EXA_PEOPLE, now)
    if not paid.key:
        own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)  # nothing was searched
        if paid.why == own.DAILY:
            return Result(error=EXA_DAILY)
        return Result(error=exa_spent_message(now, month=EXA_MONTH, today=EXA_TODAY))
    # Claimed, not locked in a transaction: Exa takes seconds to answer, and nothing
    # here holds a database connection meanwhile. Only the writes share a transaction.
    with locks.held("referrers", user.pk, job.pk) as ours:
        if not ours:
            own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)
            return Result(error=ALREADY_RUNNING)
        # Profiles often name the company by its website ("Parsewave" for Parsewave.ai),
        # so the search knows the site first, if anything free says it.
        domains.remember(job, domains.known(job, company))
        profile = get_profile(user)
        role, city = job_role(job), job_city(job)
        t = q.Target(
            domain=job.company_domain, today=timezone.localdate(now), role=role, city=city.lower()
        )
        before = ReferrerCandidate.objects.filter(user=user, job=job)
        seen_ids = set(before.values_list("provider_person_id", flat=True))
        seen_names = {n.casefold() for n in before.values_list("full_name", flat=True)}
        again = bool(seen_ids)
        looked = latest_find(user, job) is not None
        # "Find more people" looks further down the results, even when the first look
        # found nobody: the same 10 again would be the same people.
        size = 20 if again or looked else 10
        asks = exa_asks(company, profile.college_name.strip()[:200], role, city)
        answers = _run_asks(asks, size, search, paid.key)
        errors = [a for _, a in answers if isinstance(a, exa.ExaError)]
        trouble = exa_trouble(paid, [e.kind for e in errors], now)
        if len(errors) == len(answers):
            own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)
            return Result(error=trouble or errors[0].message)

        target = people.Company.of(company, job.company_domain)
        college = people.College.of(profile.college_name)
        found: list[tuple[people.Person, q.Facts]] = []
        steps: list[dict[str, Any]] = []
        profiles: set[str] = set()  # every result Exa returned, once
        cost = 0.0
        for ask, answer in answers:
            if isinstance(answer, exa.ExaError):
                steps.append({"step": ask.step, "error": answer.kind})
                continue
            cost += _ask_cost(ask, answer, size)
            kept = 0
            for result in answer.results:
                profiles.add(str(result.get("id") or result.get("url") or ""))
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

        picks = people.choose(found, t)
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
            if len(linkedin) > LINKEDIN_URL_MAX:  # a long encoded name: kept as a web link
                linkedin = ""
            rows.append(
                ReferrerCandidate(
                    user=user,
                    job=job,
                    provider=EXA,
                    provider_person_id=person.id[:100],
                    full_name=person.name[:200] or UNNAMED,
                    job_title=ranking.words_title(person.title)[:200],
                    title_levels=[lv for lv in f.levels if lv in roles.LEVELS][:5],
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
        with transaction.atomic():
            there = still_has(user.pk, job.pk)
            search_row = ReferrerSearch.objects.create(
                user=user,
                job=job if there else None,  # deleted meanwhile: what it cost still counts
                company_domain=job.company_domain[:200],
                steps={
                    "kind": ReferrerSearch.Kind.FIND,
                    "steps": steps,
                    "stopped": "error" if errors else "",
                },
                provider=exa_ledger(paid),
                cost_usd_micros=round(cost * 1_000_000),
            )
            for row in rows:
                row.search = search_row
            if there:
                ReferrerCandidate.objects.bulk_create(rows)
        forget_exa_spent()
    # Nobody at all on a job's first search: Shortlist's free search goes back, once.
    not_counted = not rows and not again and not looked and paid.counted
    if not_counted:
        own.give_back(user, ratelimit.EXA_PEOPLE, paid, now)
    left = None if paid.own else exa_left_today(user, now)
    message = _exa_summary(
        len(rows),
        company,
        left,
        again=again,
        profiles=len(profiles - {""}),
        not_counted=not_counted,
    )
    if paid.own:
        message += f" {EXA_USED_OWN}"
    if errors:
        message += f" {trouble or EXA_PARTLY}"
    return Result(message=message, new=rows)


def set_status(candidate: ReferrerCandidate, status: str) -> bool:
    if status not in SETTABLE:
        return False
    if status == ReferrerCandidate.Status.LEFT:
        if candidate.status != status:  # when they were asked stays as it was
            candidate.before_left, candidate.status = candidate.status, status
            candidate.save(update_fields=["status", "before_left"])
        return True
    candidate.status, candidate.before_left = status, ""
    candidate.status_changed_at = timezone.now()
    candidate.save(update_fields=["status", "before_left", "status_changed_at"])
    return True


def put_back(candidate: ReferrerCandidate) -> None:
    """Undo "Left the company": the request they were sent, or accepted, still stands."""
    if candidate.status != ReferrerCandidate.Status.LEFT:
        return  # a second click
    candidate.status = candidate.before_left or ReferrerCandidate.Status.SHOWN
    candidate.before_left = ""
    candidate.save(update_fields=["status", "before_left"])
