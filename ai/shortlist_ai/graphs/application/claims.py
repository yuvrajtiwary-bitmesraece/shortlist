# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Claim verification (spec 3.6 node 7): deterministic checks first, then one batched
LLM check of whether the cited evidence supports each reworded bullet.

Bullets kept word for word are their own evidence, so they skip the model. So do
bullets that already failed a deterministic check: they're going back to the drafter
anyway. A bullet the model doesn't answer for counts as unsupported.
"""

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ...llm import Generation, LLMClient
from ...profile.extract import prompt
from ...resumes.content import iter_bullets
from ...verify.checks import bullet_problems, unsupported_skills

MAX_OUTPUT_TOKENS = 2048


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class ClaimVerdict(_Strict):
    id: str = Field(description="The bullet id, for example b3.")
    supported: bool
    unsupported_phrase: str | None = Field(
        default=None, description="The exact words the evidence doesn't support."
    )


class ClaimCheck(_Strict):
    bullets: list[ClaimVerdict]


def _strip_tags(text: str) -> str:
    return re.sub(r"</?\s*(bullet|evidence|bullets)\s*>", "", text, flags=re.I)


def system_prompt() -> str:
    return prompt("claim_verification") + "\n" + prompt("common")


def user_prompt(batch: list[tuple[str, str, list[str]]]) -> str:
    lines = ["<bullets>"]
    for bullet_id, text, evidence in batch:
        lines.append(f"{bullet_id}: {_strip_tags(text)}")
        for item in evidence:
            lines.append(f"  evidence: {_strip_tags(item)}")
    lines.append("</bullets>")
    return "\n".join(lines)


async def verify(
    llm: LLMClient, content: dict[str, Any], material: dict[str, Any]
) -> tuple[dict[str, Any], Generation[ClaimCheck] | None]:
    """Findings per bullet: {"bullets": {id: {"problems": [...]}}, "skills_unsupported",
    "llm_checked"}. Every bullet gets an entry; an empty problem list means it passed."""
    texts = {e["id"]: e["text"] for e in material["evidence"]}
    findings: dict[str, dict[str, Any]] = {}
    batch: list[tuple[str, str, list[str]]] = []
    for _, _, bullet in iter_bullets(content):
        cited = [texts[i] for i in bullet["evidence_ids"] if i in texts]
        problems = bullet_problems(bullet["text"], cited)
        findings[bullet["id"]] = {"problems": problems}
        if bullet["change"] != "none" and not problems:
            batch.append((bullet["id"], bullet["text"], cited))

    generation = None
    if batch:
        generation = await llm.structured(
            "verify_claims",
            ClaimCheck,
            system_prompt(),
            user_prompt(batch),
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        verdicts = {v.id.strip().lower(): v for v in generation.value.bullets}
        for bullet_id, _, _ in batch:
            verdict = verdicts.get(bullet_id)
            if verdict is None:
                findings[bullet_id]["problems"].append(
                    "It couldn't be checked against its evidence."
                )
            elif not verdict.supported:
                phrase = (verdict.unsupported_phrase or "").strip()[:120]
                findings[bullet_id]["problems"].append(
                    f'"{phrase}" isn\'t supported by the evidence it cites.'
                    if phrase
                    else "The evidence it cites doesn't support it."
                )
    skills = unsupported_skills(
        content.get("skills") or [], material["skills"], list(texts.values())
    )
    return {
        "bullets": findings,
        "skills_unsupported": skills,
        "llm_checked": len(batch),
    }, generation


def has_problems(verification: dict[str, Any]) -> bool:
    return bool(verification.get("skills_unsupported")) or any(
        found["problems"] for found in verification["bullets"].values()
    )
