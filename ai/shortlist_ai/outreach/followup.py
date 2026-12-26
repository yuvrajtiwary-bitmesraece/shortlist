# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Follow-up messages (spec 3.11, Appendix C, Appendix D).

Web decides when a follow-up is due and who gets one (the people the user emailed or
asked for a referral); this writes the words.

- With the model: it writes one message with placeholders ({first_name}, {role},
  {company}, {resume_link}). It never sees anyone's name, and nothing about the user.
  The message is checked (at most 60 words once filled in, names the role and the
  company, greets the person, no links, numbers or pressure) and only then used.
- Otherwise, or when the model's message fails a check: the user's own follow-up
  template (Appendix C).

Either way the text is filled in code for each person, like every other message.
"""

import logging
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from ..jobs.store import JobRow
from ..llm import LLMClient, LLMError
from ..profile.extract import prompt
from . import drafts, templates
from .why_me import strip_tags, tone_problems

logger = logging.getLogger(__name__)

MAX_WORDS = 60
MAX_PEOPLE = 10
MAX_OUTPUT_TOKENS = 512
ROUNDS = (1, 2)
AI = "ai"
TEMPLATE = "template"
PLACEHOLDERS = frozenset({"first_name", "role", "company", "resume_link"})
NEEDED = ("{first_name}", "{role}", "{company}")

# Appendix D: no pressure, no guilt.
PRESSURE = (
    "urgent",
    "asap",
    "as soon as possible",
    "still waiting",
    "haven't heard",
    "have not heard",
    "no response",
    "didn't respond",
    "did not respond",
    "ignored",
    "disappointed",
    "deadline",
    "chasing",
    "final reminder",
)
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_LINKISH = re.compile(r"https?://|www\.|\S@\S|\b[\w-]{1,63}\.(?:com|in|io|org|net|dev)\b", re.I)
_DIGIT = re.compile(r"\d")


class FollowupText(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    message: str | None = Field(
        default=None,
        description="The follow-up, with {first_name}, {role}, {company} and "
        "{resume_link} where those go. Null if you can't write one.",
    )


@dataclass(frozen=True)
class Written:
    text: str  # with placeholders, filled per person by `fill()`
    source: str  # "ai" or "template"
    model: str = ""


def problems(text: str, given: dict[str, str]) -> list[str]:
    """Why a model-written follow-up can't be used ([] if it can)."""
    found: list[str] = []
    unknown = set(_PLACEHOLDER.findall(text)) - PLACEHOLDERS
    if unknown:
        found.append("It has placeholders we don't fill.")
    found += [f"It doesn't use {p}." for p in NEEDED if p not in text]
    bare = _PLACEHOLDER.sub("", text)
    if "{" in bare or "}" in bare:
        found.append("It has stray braces.")
    if _LINKISH.search(bare):
        found.append("It has a link or an address.")
    if _DIGIT.search(bare):
        found.append("It has a number.")  # nothing we gave it has one to repeat
    lowered = bare.casefold()
    found += [f'It says "{p}".' for p in PRESSURE if p in lowered]
    found += tone_problems(bare)
    if templates.words(fill(text, given)) > MAX_WORDS:
        found.append(f"It's over {MAX_WORDS} words.")
    return found


def fill(text: str, given: dict[str, str]) -> str:
    """One person's follow-up: their first name (or "there"), the role, the company and
    the resume link. A missing value takes its phrase with it ("Resume: " with no link)."""
    return templates.render(templates.prepare(text, given), given)


def given_for(who: drafts.Sender, job: JobRow, link: str, first_name: str) -> dict[str, str]:
    details = {"company": job.company, "title": job.title, "location": job.location}
    return drafts.given(who, details, job.parsed or {}, link, first_name=first_name)


def system_prompt() -> str:
    return prompt("followup") + "\n" + prompt("common")


def user_prompt(job: JobRow, round_: int) -> str:
    when = (
        "Round 1: a week after applying."
        if round_ == 1
        else "Round 2: two weeks after applying. This is the last follow-up."
    )
    role = strip_tags(job.title or (job.parsed or {}).get("title") or "")
    company = strip_tags(job.company or (job.parsed or {}).get("company") or "")
    return "\n".join(["<job>", f"{role} at {company}", "</job>", when])


async def write(
    llm: LLMClient,
    job: JobRow,
    round_: int,
    *,
    use_llm: bool,
    template: str,
    sample: dict[str, str],
) -> Written:
    """The follow-up text for this job and round. `sample` is one person's values,
    used to check the length once filled in."""
    if use_llm:
        try:
            generation = await llm.structured(
                "followup",
                FollowupText,
                system_prompt(),
                user_prompt(job, round_),
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
        except LLMError as exc:
            logger.info("followup used the template: %s", type(exc).__name__)
        else:
            text = " ".join((generation.value.message or "").split())
            found = problems(text, sample) if text else ["It's empty."]
            if not found:
                return Written(text, AI, generation.model)
            logger.info("followup used the template: %d check(s) failed", len(found))
    return Written(template, TEMPLATE)
