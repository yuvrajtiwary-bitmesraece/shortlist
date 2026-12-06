"""The Person Search queries for each step of the cascade (spec 3.9).

Every query has the same filters: the job's company website, verified recently, and a
LinkedIn URL. Each step adds its own clauses, and `must_not` skips people already shown
for this job. Dates are computed here and sent as plain YYYY-MM-DD strings: no date math.

PDL returns results in its own order (profile completeness) and has turned off custom
scoring, so a `should` clause can't change who comes back. Preferences that matter
(senior levels, recruiters) are a `should` for the record, and ranking happens in code.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from . import roles
from .roles import RoleTarget

SLOTS = 5
ALUMNI_CAP = 3
RECENT_DAYS = 180
RELAXED_DAYS = 365
TENURE_YEARS = 3
LONG_TENURE_YEARS = 5

ALUMNI = "alumni"
TENURE_SAME_ROLE = "tenure_same_role"
SAME_ROLE = "same_role"
HR_CITY = "hr_city"
LONGEST = "longest"
BUCKETS = (ALUMNI, TENURE_SAME_ROLE, SAME_ROLE, HR_CITY, LONGEST)

# PDL keeps one spelling of a city; these Indian cities have two in common use.
CITY_ALIASES = {
    "bengaluru": ("bengaluru", "bangalore"),
    "bangalore": ("bengaluru", "bangalore"),
    "gurugram": ("gurugram", "gurgaon"),
    "gurgaon": ("gurugram", "gurgaon"),
}


def years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


@dataclass(frozen=True)
class Target:
    """Who to look for. `school` and `city` are lower-case, as PDL stores them."""

    domain: str
    today: date
    school: str = ""
    role: RoleTarget | None = None
    city: str = ""

    @property
    def cities(self) -> tuple[str, ...]:
        return CITY_ALIASES.get(self.city, (self.city,)) if self.city else ()


@dataclass(frozen=True)
class Step:
    name: str
    bucket: str | None  # None: sort each person into a bucket by what their record shows
    must: tuple[dict[str, Any], ...]
    should: tuple[dict[str, Any], ...] = ()
    cap: int | None = None  # at most this many people in the bucket


def _role_clause(role: RoleTarget) -> dict[str, Any]:
    if role.sub_roles:
        return {"terms": {"job_title_sub_role": list(role.sub_roles)}}
    return {"term": {"job_title_role": role.role}}


def _started_by(day: date) -> dict[str, Any]:
    return {"range": {"job_start_date": {"lte": day.isoformat()}}}


def steps(t: Target) -> list[Step]:
    """The first pass, in order. Steps without what they need are left out."""
    plan: list[Step] = []
    if t.school:
        plan.append(
            Step(
                ALUMNI,
                ALUMNI,
                ({"term": {"education.school.name": t.school}},),
                cap=ALUMNI_CAP,
            )
        )
    if t.role:
        tenure = years_before(t.today, TENURE_YEARS)
        plan.append(
            Step(TENURE_SAME_ROLE, TENURE_SAME_ROLE, (_role_clause(t.role), _started_by(tenure)))
        )
        plan.append(
            Step(
                SAME_ROLE,
                SAME_ROLE,
                (_role_clause(t.role),),
                should=({"terms": {"job_title_levels": list(roles.SENIOR_LEVELS)}},),
            )
        )
    if t.city:
        plan.append(
            Step(
                HR_CITY,
                HR_CITY,
                (
                    {"term": {"job_title_role": roles.HR_ROLE}},
                    {"terms": {"location_locality": list(t.cities)}},
                ),
                should=({"term": {"job_title_sub_role": roles.RECRUITING}},),
            )
        )
    longest = {"terms": {"job_title_role": [roles.ENGINEERING, roles.HR_ROLE]}}
    long_ago = years_before(t.today, LONG_TENURE_YEARS)
    plan.append(Step("longest_5y", LONGEST, (longest, _started_by(long_ago))))
    plan.append(Step(LONGEST, LONGEST, (longest,)))
    return plan


def relaxed_step(t: Target) -> Step:
    """The second pass, only if slots are still empty: one query for everyone the first
    pass looked for, verified in the last year. One query, not the whole cascade again,
    keeps a search under PDL's ~10 requests a minute."""
    wanted = [roles.ENGINEERING, roles.HR_ROLE]
    if t.role and t.role.role not in wanted:
        wanted.append(t.role.role)
    return Step("relaxed", None, ({"terms": {"job_title_role": wanted}},))


def query(
    step: Step, t: Target, *, verified_days: int, exclude: Iterable[str] = ()
) -> dict[str, Any]:
    since = t.today - timedelta(days=verified_days)
    must: list[dict[str, Any]] = [
        {"term": {"job_company_website": t.domain}},
        {"range": {"job_last_verified": {"gte": since.isoformat()}}},
        {"exists": {"field": "linkedin_url"}},
        *step.must,
    ]
    clauses: dict[str, Any] = {"must": must}
    if step.should:
        clauses["should"] = list(step.should)
    shown = sorted(set(exclude))
    if shown:
        clauses["must_not"] = [{"terms": {"id": shown}}]
    return {"bool": clauses}


# --- What a returned record shows ---


@dataclass(frozen=True)
class Facts:
    """The parts of a PDL record the ranking and reasons use."""

    id: str
    role: str
    sub_role: str
    levels: tuple[str, ...]
    start: date | None
    verified: date | None
    alumni: bool
    in_city: bool

    def same_role(self, role: RoleTarget | None) -> bool:
        if role is None:
            return False
        if role.sub_roles:
            return self.sub_role in role.sub_roles
        return self.role == role.role

    @property
    def is_hr(self) -> bool:
        return self.role == roles.HR_ROLE


def parse_date(value: object) -> date | None:
    """PDL dates are YYYY-MM-DD, YYYY-MM or YYYY."""
    text = str(value or "").strip()
    parts = text.split("-")
    try:
        if len(parts) == 3:
            return date(int(parts[0]), int(parts[1]), int(parts[2]))
        if len(parts) == 2:
            return date(int(parts[0]), int(parts[1]), 1)
        if len(parts) == 1 and len(text) == 4:
            return date(int(text), 1, 1)
    except ValueError:
        return None
    return None


def _school_names(person: dict[str, Any]) -> set[str]:
    names = set()
    for item in person.get("education") or []:
        school = item.get("school") if isinstance(item, dict) else None
        if isinstance(school, dict) and school.get("name"):
            names.add(str(school["name"]).strip().lower())
    return names


def facts(person: dict[str, Any], t: Target) -> Facts:
    levels = person.get("job_title_levels") or []
    locality = str(person.get("location_locality") or "").strip().lower()
    return Facts(
        id=str(person.get("id") or ""),
        role=str(person.get("job_title_role") or ""),
        sub_role=str(person.get("job_title_sub_role") or ""),
        levels=tuple(str(level) for level in levels if level) if isinstance(levels, list) else (),
        start=parse_date(person.get("job_start_date")),
        verified=parse_date(person.get("job_last_verified")),
        alumni=bool(t.school) and t.school in _school_names(person),
        in_city=bool(locality) and locality in t.cities,
    )


def classify(f: Facts, t: Target, *, alumni_room: bool) -> str:
    """The bucket for someone found by the relaxed pass."""
    if f.alumni and alumni_room:
        return ALUMNI
    if f.same_role(t.role):
        tenure = years_before(t.today, TENURE_YEARS)
        return TENURE_SAME_ROLE if f.start and f.start <= tenure else SAME_ROLE
    if f.is_hr and f.in_city:
        return HR_CITY
    return LONGEST
