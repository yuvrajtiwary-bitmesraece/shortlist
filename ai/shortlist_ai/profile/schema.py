# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Structured output for profile extraction (spec 3.4).

Field descriptions are sent to the model as part of the JSON schema, so they double as
instructions. Unknown values are null, never guessed. No string length limits here:
Gemini's JSON schema support doesn't list maxLength, and a long bullet must not fail
the whole extraction (the web service caps evidence text at 1,000 characters).

No list limits in the schema either. With `maxItems` on these nested lists, Gemini
refused the whole schema on both Flash-Lite models: "The specified schema produces a
constraint that has too many states for serving" (production, 2026-12-07). The caps
apply after parsing instead: extra items are dropped, never an error.
"""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _first(n: int) -> AfterValidator:
    """Keeps the first `n` items of a list."""
    return AfterValidator(lambda items: items[:n])


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Education(_Strict):
    school: str | None = Field(default=None, description="Institution name as written.")
    degree: str | None = Field(default=None, description="For example B.Tech, B.E., M.Sc.")
    field: str | None = Field(default=None, description="Field of study as written.")
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(default=None, description="End date exactly as written.")
    score: str | None = Field(default=None, description="CGPA or percentage exactly as written.")
    location: str | None = Field(default=None, description="The school's city, as written.")


class Experience(_Strict):
    org: str | None = Field(default=None, description="Company or organisation.")
    title: str | None = Field(default=None, description="Role or job title.")
    location: str | None = None
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(
        default=None, description='End date exactly as written, e.g. "Present".'
    )
    bullets: Annotated[list[str], _first(30)] = Field(
        default_factory=list, description="Each bullet copied verbatim."
    )


class Project(_Strict):
    name: str | None = None
    tech: Annotated[list[str], _first(30)] = Field(
        default_factory=list, description="Technologies named for this project."
    )
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(default=None, description="End date exactly as written.")
    bullets: Annotated[list[str], _first(30)] = Field(
        default_factory=list, description="Each bullet copied verbatim."
    )
    links: Annotated[list[str], _first(5)] = Field(
        default_factory=list,
        description="Every [URL_n] token on the project's heading line or in its bullets.",
    )


class Other(_Strict):
    """An entry from a section that isn't one of the others: open source, publications,
    research, leadership, volunteering and the like."""

    section: str | None = Field(
        default=None, description='The section heading as written, e.g. "Open Source".'
    )
    title: str | None = Field(
        default=None, description="The entry's own line: role, contribution or title."
    )
    org: str | None = Field(
        default=None, description="Organisation, project, programme or venue, if named."
    )
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(default=None, description="End date exactly as written.")
    links: Annotated[list[str], _first(5)] = Field(
        default_factory=list, description="Every [URL_n] token on the entry's lines."
    )
    bullets: Annotated[list[str], _first(30)] = Field(
        default_factory=list, description="Each bullet copied verbatim."
    )


class ProfileExtraction(_Strict):
    city: str | None = Field(
        default=None, description="The city in the contact line at the top, as written."
    )
    education: Annotated[list[Education], _first(10)] = Field(default_factory=list)
    experiences: Annotated[list[Experience], _first(20)] = Field(default_factory=list)
    projects: Annotated[list[Project], _first(20)] = Field(default_factory=list)
    skills: Annotated[list[str], _first(150)] = Field(
        default_factory=list,
        description="Technologies and tools only, one per item.",
    )
    skill_lines: Annotated[list[str], _first(20)] = Field(
        default_factory=list,
        description="Each line of the skills section, copied verbatim.",
    )
    achievements: Annotated[list[str], _first(30)] = Field(
        default_factory=list,
        description="Achievements, awards, certifications or positions, each copied verbatim.",
    )
    other: Annotated[list[Other], _first(20)] = Field(
        default_factory=list,
        description="Entries from every other section, so that nothing is left out.",
    )
