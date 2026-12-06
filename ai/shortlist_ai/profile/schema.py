"""Structured output for profile extraction (spec 3.4).

Field descriptions are sent to the model as part of the JSON schema, so they double as
instructions. Unknown values are null, never guessed. No string length limits here:
Gemini's JSON schema support doesn't list maxLength, and a long bullet must not fail
the whole extraction (the web service caps evidence text at 1,000 characters).
"""

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Education(_Strict):
    school: str | None = Field(default=None, description="Institution name as written.")
    degree: str | None = Field(default=None, description="For example B.Tech, B.E., M.Sc.")
    field: str | None = Field(default=None, description="Field of study as written.")
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(default=None, description="End date exactly as written.")
    score: str | None = Field(default=None, description="CGPA or percentage exactly as written.")


class Experience(_Strict):
    org: str | None = Field(default=None, description="Company or organisation.")
    title: str | None = Field(default=None, description="Role or job title.")
    location: str | None = None
    start: str | None = Field(default=None, description="Start date exactly as written.")
    end: str | None = Field(
        default=None, description='End date exactly as written, e.g. "Present".'
    )
    bullets: list[str] = Field(
        default_factory=list, description="Each bullet copied verbatim.", max_length=30
    )


class Project(_Strict):
    name: str | None = None
    tech: list[str] = Field(
        default_factory=list, description="Technologies named for this project.", max_length=30
    )
    bullets: list[str] = Field(
        default_factory=list, description="Each bullet copied verbatim.", max_length=30
    )
    link: str | None = Field(
        default=None, description="The [URL_n] token on the project's line, if any."
    )


class ProfileExtraction(_Strict):
    education: list[Education] = Field(default_factory=list, max_length=10)
    experiences: list[Experience] = Field(default_factory=list, max_length=20)
    projects: list[Project] = Field(default_factory=list, max_length=20)
    skills: list[str] = Field(
        default_factory=list,
        description="Technologies and tools only, one per item.",
        max_length=150,
    )
    skill_lines: list[str] = Field(
        default_factory=list,
        description="Each line of the skills section, copied verbatim.",
        max_length=20,
    )
    achievements: list[str] = Field(
        default_factory=list,
        description="Achievements, awards, certifications or positions, each copied verbatim.",
        max_length=30,
    )
