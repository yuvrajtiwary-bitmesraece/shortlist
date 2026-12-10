# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Structured output for job parsing (spec 3.5).

The enums match EarlyBird's (RoleCategory, Seniority, WorkMode, EmploymentType in its
PostingTags/RoleCategory), lower-cased, so EarlyBird jobs and pasted jobs share one
vocabulary. List lengths are capped in code after parsing (`clean`), not in the
schema: a 13th must-have shouldn't fail the whole call.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_MUST = 12
MAX_NICE = 8
MAX_YEARS = 40

WorkMode = Literal["remote", "hybrid", "onsite", "unknown"]
EmploymentType = Literal["full_time", "internship", "contract", "part_time", "unknown"]
Seniority = Literal["intern", "new_grad", "junior", "mid", "senior", "staff_plus", "unknown"]
RoleCategory = Literal[
    "backend",
    "frontend",
    "fullstack",
    "mobile",
    "data_engineering",
    "data_science_ml",
    "devops_sre_cloud",
    "qa_test",
    "security",
    "embedded",
    "product_management",
    "data_analysis",
    "engineering_management",
    "other",
]
DegreeLevel = Literal["none", "diploma", "bachelor", "master", "phd"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Requirement(_Strict):
    text: str = Field(description="One requirement, in words close to the post's own.")
    skills: list[str] = Field(
        default_factory=list, description="Technologies and tools named in this requirement."
    )


class EducationRequirement(_Strict):
    text: str | None = Field(default=None, description="The education line as written.")
    min_degree: DegreeLevel | None = Field(
        default=None, description="The lowest degree level that meets the requirement."
    )
    required: bool = Field(
        default=False, description="True only if the post requires it, not just prefers it."
    )
    fields: list[str] = Field(default_factory=list, description="Fields of study named.")


class ParsedJob(_Strict):
    title: str | None = None
    company: str | None = None
    location: str | None = Field(default=None, description="Location as written.")
    cities: list[str] = Field(default_factory=list, description="Cities the job is based in.")
    work_mode: WorkMode = "unknown"
    employment_type: EmploymentType = "unknown"
    min_years: float | None = Field(default=None, description="Only if the post states it.")
    max_years: float | None = Field(default=None, description="Only if the post states it.")
    seniority: Seniority = "unknown"
    role_category: RoleCategory = "other"
    must_have: list[Requirement] = Field(
        default_factory=list, description="Explicit requirements. At most 12."
    )
    nice_to_have: list[Requirement] = Field(
        default_factory=list, description="Preferred or bonus items. At most 8."
    )
    education_requirements: EducationRequirement | None = None
    other_requirements: list[str] = Field(default_factory=list)
    application_questions: list[str] = Field(default_factory=list)
    job_id: str | None = Field(default=None, description="Only if printed in the post.")


def _dedupe(items: list[Requirement], limit: int) -> list[Requirement]:
    seen: set[str] = set()
    out = []
    for item in items:
        key = " ".join(item.text.casefold().split())
        if key and key not in seen:
            seen.add(key)
            out.append(item)
    return out[:limit]


def _years(value: float | None) -> float | None:
    if value is None or value < 0 or value > MAX_YEARS:
        return None
    return value


def clean(job: ParsedJob) -> ParsedJob:
    """Caps, duplicates and impossible values, fixed in code (never trusted)."""
    must = _dedupe(job.must_have, MAX_MUST)
    must_keys = {" ".join(r.text.casefold().split()) for r in must}
    nice = [
        r
        for r in _dedupe(job.nice_to_have, 99)
        if " ".join(r.text.casefold().split()) not in must_keys
    ]
    low, high = _years(job.min_years), _years(job.max_years)
    if low is not None and high is not None and high < low:
        high = None
    return job.model_copy(
        update={
            "must_have": must,
            "nice_to_have": nice[:MAX_NICE],
            "min_years": low,
            "max_years": high,
            "cities": list(dict.fromkeys(c for c in job.cities if c)),
        }
    )
