# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The cold email's "why me" line (spec 3.8, Appendix D).

One sentence of at most 25 words, citing only proven must-haves and their evidence.
The model sees short ids (e1, e2, …), never the user's name or contact details. Its
line goes in only if it passes the same deterministic checks as resume bullets (every
number and tool in it is in the evidence it cites); otherwise the email goes out
without one. The line is a nice-to-have, so any failure here is soft.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..llm import LLMClient, LLMError
from ..profile.extract import prompt
from ..verify.checks import bullet_problems

logger = logging.getLogger(__name__)

MAX_WORDS = 25
MAX_OUTPUT_TOKENS = 512
MAX_EVIDENCE = 12

# Phrases the spec's tone rule names or implies (spec 3.8: no clichés, no emojis).
CLICHES = (
    "writing to express",
    "i am excited",
    "i'm excited",
    "passionate",
    "hard-working",
    "hardworking",
    "team player",
    "go-getter",
    "self-starter",
    "perfect fit",
    "dream job",
)
_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿️]")
# A hidden link in the user's evidence. It means nothing in a message or an answer, and
# the model is told to keep such tokens, so they're taken out before and after.
_LINK_TOKEN = re.compile(r"(?<!\s)\s*[(\[]?\[URL_\d+\][)\]]?")
_TAGS = re.compile(r"</?\s*(job|proven|evidence|questions)\s*>", re.I)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class WhyMe(_Strict):
    line: str | None = Field(
        default=None, description="One sentence, at most 25 words. Null if nothing fits."
    )
    cites: list[str] = Field(default_factory=list, description="Evidence ids the line uses.")


@dataclass(frozen=True)
class Line:
    text: str = ""  # empty: the email goes without a "why me" line
    evidence_ids: tuple[str, ...] = ()
    left_out: str = ""  # why there's no line, in plain words


def strip_tags(text: str) -> str:
    """Untrusted text can't open or close the prompt's own sections."""
    return " ".join(_TAGS.sub(" ", text).split())


def without_links(text: str) -> str:
    return " ".join(_LINK_TOKEN.sub("", text).split())


def words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def tone_problems(text: str) -> list[str]:
    lowered = text.casefold()
    problems = [f'It uses "{c}".' for c in CLICHES if c in lowered]
    if _EMOJI.search(text):
        problems.append("It has an emoji.")
    return problems


def proven_material(
    fit_rows: list[dict[str, Any]], evidence: dict[str, list[dict[str, Any]]]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Proven must-haves, and the text of the evidence they cite (by evidence id)."""
    texts = {hit["id"]: hit["text"] for hits in evidence.values() for hit in hits}
    rows = [
        row for row in fit_rows
        if row.get("kind") == "must" and row.get("status") == "proven"
        and any(i in texts for i in row.get("evidence_ids") or [])
    ]  # fmt: skip
    cited: dict[str, str] = {}
    for row in rows:
        for evidence_id in row.get("evidence_ids") or []:
            if evidence_id in texts and len(cited) < MAX_EVIDENCE:
                cited.setdefault(evidence_id, texts[evidence_id])
    return rows, cited


def system_prompt() -> str:
    return prompt("why_me") + "\n" + prompt("common")


def user_prompt(
    job: dict[str, Any],
    rows: list[dict[str, Any]],
    short_ids: dict[str, str],
    texts: dict[str, str],
) -> str:
    lines = ["<job>", strip_tags(f"{job.get('title') or ''} at {job.get('company') or ''}")]
    lines += ["</job>", "<proven>"]
    for row in rows:
        ids = ", ".join(short_ids[i] for i in row.get("evidence_ids") or [] if i in short_ids)
        lines.append(f"{row['id']}: {strip_tags(row['text'])} (shown by {ids})")
    lines += ["</proven>", "<evidence>"]
    for evidence_id, short in short_ids.items():
        lines.append(f"{short}: {without_links(strip_tags(texts[evidence_id]))}")
    lines.append("</evidence>")
    return "\n".join(lines)


def check(output: WhyMe, short_ids: dict[str, str], texts: dict[str, str]) -> Line:
    by_short = {short: evidence_id for evidence_id, short in short_ids.items()}
    text = without_links(output.line or "")
    if not text:
        return Line(left_out="Nothing in your proven must-haves made a strong line.")
    cites = [by_short[c.strip().lower()] for c in output.cites if c.strip().lower() in by_short]
    if not cites:
        return Line(left_out="The line didn't cite your evidence, so we left it out.")
    if words(text) > MAX_WORDS:
        return Line(left_out=f"The line ran over {MAX_WORDS} words, so we left it out.")
    problems = bullet_problems(text, [texts[c] for c in cites]) + tone_problems(text)
    if problems:
        return Line(left_out="The line said something your evidence doesn't, so we left it out.")
    if text[-1] not in ".!?":
        text += "."
    return Line(text=text, evidence_ids=tuple(dict.fromkeys(cites)))


async def why_me_line(
    llm: LLMClient,
    job: dict[str, Any],
    fit_rows: list[dict[str, Any]],
    evidence: dict[str, list[dict[str, Any]]],
) -> Line:
    rows, texts = proven_material(fit_rows, evidence)
    if not rows:
        return Line(left_out='No must-have is proven yet, so there\'s no "why me" line.')
    short_ids = {evidence_id: f"e{n}" for n, evidence_id in enumerate(texts, start=1)}
    try:
        generation = await llm.structured(
            "why_me",
            WhyMe,
            system_prompt(),
            user_prompt(job, rows, short_ids, texts),
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    except LLMError as exc:
        logger.info("why_me line skipped: %s", type(exc).__name__)
        return Line(left_out='Our AI couldn\'t write the "why me" line this time.')
    return check(generation.value, short_ids, texts)
