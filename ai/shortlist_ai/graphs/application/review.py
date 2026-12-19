# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Before and after the human review (spec 3.6 nodes 9-10).

`settle()` runs when the draft/verify/critic loop is done: any bullet still unsupported
goes back to the user's original line, unsupported skills are dropped, and the bullet
budget is enforced. Each change is noted on the bullet, so the review screen can say
what happened and why.

`apply_decisions()` applies the user's choices (keep / original / edit / remove). Edited
bullets get the same deterministic checks; an edit that names a number or tool its
evidence doesn't contain is allowed, but only after the user confirms it.
"""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...resumes.content import drop_lowest_bullet, iter_bullets, normalize, same_wording
from ...verify.checks import bullet_problems
from ...verify.critic import (
    MAX_BULLET_CHARS,
    MAX_BULLETS,
    MAX_OTHER,
    MAX_PROJECTS,
    MAX_TOTAL_BULLETS,
)

MAX_EDIT_CHARS = 1000  # as long as a line of the user's own resume can be


class BulletDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal["keep", "original", "edit", "remove"] = "keep"
    text: str | None = Field(default=None, max_length=MAX_EDIT_CHARS)


class ReviewInput(BaseModel):
    """What the review screen sends back (POST /v1/runs/{id}/resume)."""

    model_config = ConfigDict(extra="forbid")

    decisions: dict[str, BulletDecision] = Field(default_factory=dict, max_length=64)
    confirm_unproven: bool = False


def _revert(bullet: dict[str, Any], why: str) -> None:
    bullet["text"] = bullet["original_text"]
    bullet["change"] = "none"
    bullet["note"] = f"We kept your original line: {why}"


def settle(
    content: dict[str, Any], verification: dict[str, Any], critic: dict[str, Any]
) -> dict[str, Any]:
    out = copy.deepcopy(content)
    found = verification.get("bullets") or {}
    for _, _, bullet in iter_bullets(out):
        problems = (found.get(bullet["id"]) or {}).get("problems") or []
        if bullet["change"] == "none":
            continue
        if problems:
            _revert(bullet, " ".join(problems))
        elif (
            len(normalize(bullet["text"]))
            > MAX_BULLET_CHARS
            >= len(normalize(bullet["original_text"]))
        ):
            _revert(bullet, f"the new one was over {MAX_BULLET_CHARS} characters.")
    style = {s["bullet"]: s["problem"] for s in critic.get("style") or []}
    for _, _, bullet in iter_bullets(out):
        if bullet["id"] in style and not bullet["note"]:
            bullet["note"] = style[bullet["id"]]

    dropped = {s.casefold() for s in verification.get("skills_unsupported") or []}
    out["skills"] = [s for s in out.get("skills") or [] if s.casefold() not in dropped]

    for section in out["sections"]:
        if section["kind"] == "projects":
            section["items"] = section["items"][:MAX_PROJECTS]
        elif section["kind"] == "other":
            section["items"] = section["items"][:MAX_OTHER]
        for item in section["items"]:
            bullets = item["bullets"]
            while len(bullets) > MAX_BULLETS.get(section["kind"], 3):
                worst = max(range(len(bullets)), key=lambda i: (bullets[i].get("rank", i), i))
                bullets.pop(worst)
    while sum(1 for _ in iter_bullets(out)) > MAX_TOTAL_BULLETS:
        drop_lowest_bullet(out)
    return out


def apply_decisions(
    content: dict[str, Any], review: ReviewInput, evidence_texts: dict[str, str]
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The approved content, and the unproven edits ({bullet id: problems}). Bullet ids
    stay as the review screen showed them."""
    out = copy.deepcopy(content)
    unproven: dict[str, list[str]] = {}
    for section in out["sections"]:
        for item in section["items"]:
            kept = []
            for bullet in item["bullets"]:
                decision = review.decisions.get(bullet["id"], BulletDecision())
                if decision.action == "remove":
                    continue
                if decision.action == "original":
                    bullet["text"] = bullet["original_text"]
                    bullet["change"] = "none"
                elif decision.action == "edit":
                    text = " ".join((decision.text or "").split())
                    if text and not same_wording(text, bullet["text"]):
                        bullet["text"] = text
                        bullet["change"] = (
                            "none"
                            if same_wording(text, bullet["original_text"])
                            else "edited_by_you"
                        )
                        cited = [
                            evidence_texts[i] for i in bullet["evidence_ids"] if i in evidence_texts
                        ]
                        problems = bullet_problems(text, cited)
                        if problems:
                            unproven[bullet["id"]] = problems
                            bullet["note"] = "Not found in your sources: " + " ".join(problems)
                kept.append(bullet)
            item["bullets"] = kept
    return out, unproven
