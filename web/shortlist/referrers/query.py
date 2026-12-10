# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Who a referrer search looks for, and what a found person's record shows (spec 3.9).

The buckets order the people found: alumni of the user's college, people long in the
job's role, the same role, HR in the job's city, then everyone else by time at the
company. `people.py` reads Exa's records into `Facts`; `ranking.py` orders them and
writes the reason tags.
"""

from dataclasses import dataclass
from datetime import date

from . import roles
from .roles import RoleTarget

TENURE_YEARS = 3

ALUMNI = "alumni"
TENURE_SAME_ROLE = "tenure_same_role"
SAME_ROLE = "same_role"
HR_CITY = "hr_city"
LONGEST = "longest"
BUCKETS = (ALUMNI, TENURE_SAME_ROLE, SAME_ROLE, HR_CITY, LONGEST)

# These Indian cities have two spellings in common use.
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
    """Who to look for. `city` is lower-case."""

    domain: str
    today: date
    role: RoleTarget | None = None
    city: str = ""

    @property
    def cities(self) -> tuple[str, ...]:
        return CITY_ALIASES.get(self.city, (self.city,)) if self.city else ()


@dataclass(frozen=True)
class Facts:
    """The parts of a person's record the ranking and reasons use."""

    id: str
    role: str
    sub_role: str
    levels: tuple[str, ...]
    start: date | None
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
    """A date written YYYY-MM-DD, YYYY-MM or YYYY."""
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


def classify(f: Facts, t: Target) -> str:
    """The bucket for someone who isn't counted as alumni."""
    if f.same_role(t.role):
        tenure = years_before(t.today, TENURE_YEARS)
        return TENURE_SAME_ROLE if f.start and f.start <= tenure else SAME_ROLE
    if f.is_hr and f.in_city:
        return HR_CITY
    return LONGEST
