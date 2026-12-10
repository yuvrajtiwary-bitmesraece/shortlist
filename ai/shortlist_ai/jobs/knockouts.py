# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Deal-breakers ("knockouts", spec 3.5): plain rules, no AI.

This is the only copy of the rules. The job page gets them from /v1/jobs/parse and
the agent uses them at its knockout gate, so the two can never disagree.
"""

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

from .schema import ParsedJob

Severity = Literal["block", "warn", "info"]

_DEGREE_ORDER = {"none": 0, "diploma": 1, "bachelor": 2, "master": 3, "phd": 4}
_DEGREE_NAMES = {"diploma": "diploma", "bachelor": "bachelor's", "master": "master's", "phd": "PhD"}
# Checked in this order: "M.Tech" must not match the bachelor pattern's "Tech".
_DEGREE_PATTERNS = (
    ("phd", re.compile(r"\bph\.?\s?d\b|\bdoctor", re.I)),
    (
        "master",
        re.compile(
            r"\bm\.?\s?(tech|e|s|sc|ca|ba|com|phil|des)\b\.?|\bmaster|\bmba\b|\bmca\b", re.I
        ),
    ),
    (
        "bachelor",
        re.compile(
            r"\bb\.?\s?(tech|e|s|sc|ca|ba|com|arch|des)\b\.?|\bbachelor|\bbca\b|\bbba\b|\bundergrad",
            re.I,
        ),
    ),
    ("diploma", re.compile(r"\bdiploma\b", re.I)),
)
# Old and new names of the same city count as the same city.
_CITY_ALIASES = {
    "bangalore": "bengaluru",
    "gurgaon": "gurugram",
    "bombay": "mumbai",
    "madras": "chennai",
    "calcutta": "kolkata",
    "new delhi": "delhi",
    "poona": "pune",
    "trivandrum": "thiruvananthapuram",
}


@dataclass(frozen=True)
class Knockout:
    type: Literal["experience", "seniority", "location", "degree"]
    detail: str
    severity: Severity

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProfileFacts:
    years_experience: float = 0.0
    city: str = ""
    degree: str = ""


def _number(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:g}"


def degree_level(degree: str) -> str | None:
    for level, pattern in _DEGREE_PATTERNS:
        if pattern.search(degree):
            return level
    return None


def city_key(city: str) -> str:
    name = city.split(",")[0].strip().casefold()
    name = re.sub(r"\s+", " ", name)
    return _CITY_ALIASES.get(name, name)


def knockouts(job: ParsedJob, me: ProfileFacts) -> list[Knockout]:
    found: list[Knockout] = []
    years = max(me.years_experience, 0.0)
    if job.min_years is not None and job.min_years > years + 1:
        found.append(
            Knockout(
                "experience",
                f"Asks for {_number(job.min_years)}+ years; you have {_number(years)}.",
                "block",
            )
        )
    if job.seniority in ("senior", "staff_plus"):
        level = "senior" if job.seniority == "senior" else "staff-level"
        found.append(Knockout("seniority", f"This is a {level} role.", "block"))
    if job.work_mode == "onsite" and me.city and job.cities:
        mine = city_key(me.city)
        if all(city_key(c) != mine for c in job.cities):
            places = ", ".join(job.cities[:3])
            found.append(
                Knockout("location", f"Onsite in {places}; your city is {me.city}.", "info")
            )
    edu = job.education_requirements
    if edu and edu.required and edu.min_degree and edu.min_degree != "none":
        mine_level = degree_level(me.degree)
        if mine_level is not None and _DEGREE_ORDER[mine_level] < _DEGREE_ORDER[edu.min_degree]:
            found.append(
                Knockout("degree", f"Requires a {_DEGREE_NAMES[edu.min_degree]} degree.", "warn")
            )
    return found


def question(blocks: list[Knockout]) -> str:
    """The knockout gate's question, from the first blocking knockout."""
    first = blocks[0]
    if first.type == "experience":
        asked = first.detail.split(";")[0].removeprefix("Asks for ")
        return f"This job asks for {asked}. Prepare anyway?"
    return f"{first.detail} Prepare anyway?"
