# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Profile extraction: masked resume text → ProfileExtraction (spec 3.4, Appendix D).

The model is told to copy bullets verbatim; `not_verbatim()` checks that it did, so the
confirm screen can flag any line that isn't word-for-word in the resume.
"""

import re
import unicodedata
from functools import cache
from importlib.resources import files

from ..llm import Generation, LLMClient
from .schema import ProfileExtraction

MAX_OUTPUT_TOKENS = 8192  # a dense 2-page resume is about 2,500 output tokens

# Curly quotes and long dashes compare equal to their plain forms.
_PUNCTUATION = str.maketrans("‘’“”–—", "''\"\"--")  # noqa: RUF001
_BULLET_SYMBOLS = "•●○◦▪▫■□‣⁃∙·-–—*>"  # noqa: RUF001 (these are the symbols we strip)


@cache
def prompt(name: str) -> str:
    return (files("shortlist_ai.graphs.application") / "prompts" / f"{name}.md").read_text(
        encoding="utf-8"
    )


def system_prompt() -> str:
    return prompt("profile_extraction") + "\n" + prompt("common")


def user_prompt(masked_text: str) -> str:
    # The resume can't close our delimiter early: drop any look-alike tags inside it.
    safe = re.sub(r"</?\s*resume\s*>", "", masked_text, flags=re.IGNORECASE)
    return f"<resume>\n{safe}\n</resume>"


def _canonical(text: str) -> str:
    """Compare text ignoring case, spacing, line wraps and quote/dash styles. A hyphen
    after a letter goes with the space after it: a word broken over two lines
    ("imple-" + "mentation") reads the same whole, and so does "real-" + "time". A range
    of numbers keeps its dash ("5-10" isn't "510")."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate(_PUNCTUATION)
    text = re.sub(r"(?<=[^\W\d])-\s*(?=\w)", "", text)
    text = re.sub(r"(?<=\d)-\s*\n\s*", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def not_verbatim(extraction: ProfileExtraction, masked_text: str) -> list[str]:
    """Bullets, skill lines and achievements that aren't word-for-word in the resume."""
    source = _canonical(masked_text)
    lines: list[str] = [b for e in extraction.experiences for b in e.bullets]
    lines += [b for p in extraction.projects for b in p.bullets]
    lines += [b for o in extraction.other for b in o.bullets]
    lines += extraction.skill_lines + extraction.achievements
    flagged = []
    for line in lines:
        needle = _canonical(line.lstrip(_BULLET_SYMBOLS + " "))
        if needle and needle not in source:
            flagged.append(line)
    return flagged


async def extract_profile(llm: LLMClient, masked_text: str) -> Generation[ProfileExtraction]:
    return await llm.structured(
        "extract_profile",
        ProfileExtraction,
        system_prompt(),
        user_prompt(masked_text),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )
