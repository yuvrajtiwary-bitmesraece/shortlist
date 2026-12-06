"""Finding referrers for one job with the user's own PDL key (spec 3.9).

1. Resolve the company (and the user's college) with PDL's free cleaners, once; the
   results are saved on the job and the profile.
2. Run the cascade: never more than 5 credits, never more than the credits left.
3. Save who was found, count the credits, and note what PDL said is left.

Searches for one (user, job) are serialised with a transaction-level advisory lock, so
a double click can't spend credits twice.
"""

import contextlib
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.jobs.models import Job
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile

from . import cascade, links, pdl, ranking, roles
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
    """The latest search's people (and replacements since), plus anyone the user is
    working with from an earlier search. People who left go last."""
    found = latest_find(user, job)
    if found is None:
        return []
    rows = ReferrerCandidate.objects.filter(user=user, job=job).filter(
        Q(created_at__gte=found.created_at) | Q(status__in=ReferrerCandidate.TRACKED)
    )
    return sorted(rows, key=_order)


# --- Searching ---


def _lock_key(user_id: Any, job_id: Any) -> int:
    digest = hashlib.blake2b(f"referrers:{user_id}:{job_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _try_lock(user_id: Any, job_id: Any) -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [_lock_key(user_id, job_id)])
        (locked,) = cursor.fetchone()
    return bool(locked)


def _candidate(
    item: cascade.Found, search: ReferrerSearch, t: q.Target, labels: dict[str, str]
) -> ReferrerCandidate:
    f, person = item.facts, item.person
    return ReferrerCandidate(
        search=search,
        user_id=search.user_id,
        job_id=search.job_id,
        provider_person_id=f.id[:100],
        full_name=ranking.words_title(str(person.get("full_name") or ""))[:200] or "Name not shown",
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
) -> Result:
    """Run a search for `slots` people and save them. `kind` is "find" (the first 5, or
    a Refresh) or "replace" (1 person for someone who left)."""
    now = timezone.now()
    cred = credential(user)
    if cred is None or not usable(cred):
        return Result(error=NO_KEY)
    company = job.display_company
    if not company:
        return Result(error=NO_COMPANY)
    if not ratelimit.hit(user.pk, ratelimit.REFERRER_SEARCHES, now):
        return Result(error=TOO_MANY)
    left = credits_left(cred, now)
    if left <= 0:
        return Result(error=pdl.MESSAGES[pdl.OUT_OF_CREDITS])
    key = keys.reveal(cred)
    with transaction.atomic():
        if not _try_lock(user.pk, job.pk):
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
        alumni_taken = 0
        if kind == ReferrerSearch.Kind.REPLACE:
            alumni_taken = sum(
                1
                for c in visible(user, job)
                if c.bucket == q.ALUMNI and c.status != ReferrerCandidate.Status.LEFT
            )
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
