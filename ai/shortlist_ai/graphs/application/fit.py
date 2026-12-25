# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Fit check (spec 3.6 node 4): the model marks each requirement proven / partial /
missing and cites evidence; code checks the citations and computes the score.

The model sees short ids (r1, e1) instead of UUIDs: fewer tokens, and an id it makes
up can't collide with a real one. Citations of ids it wasn't shown are dropped, and a
proven or partial mark left with no evidence becomes missing.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...jobs.knockouts import Knockout
from ...llm import Generation, LLMClient
from ...profile.extract import prompt

MAX_OUTPUT_TOKENS = 4096
BLOCK_CAP = 40
POINTS = {"proven": 1.0, "partial": 0.5, "missing": 0.0}
NICE_WEIGHT = 0.5

Status = Literal["proven", "partial", "missing"]
Recommendation = Literal["apply", "stretch", "skip"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Verdict(_Strict):
    id: str = Field(description="The requirement id, for example r1.")
    status: Status
    evidence: list[str] = Field(
        default_factory=list, description="Ids of supporting evidence, for example e3."
    )
    note: str | None = Field(default=None, description="One short line.")


class FitCheck(_Strict):
    requirements: list[Verdict]
    summary: str = Field(description="Two or three sentences.")
    recommendation: Recommendation


def _names(text: str, skill: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(skill)}(?![a-z0-9+#])", text, re.IGNORECASE))


@dataclass(frozen=True)
class Requirement:
    id: str  # r1, r2, …
    kind: Literal["must", "nice"]
    text: str
    skills: tuple[str, ...] = ()

    def query(self) -> str:
        """What hybrid search looks for: the requirement plus its named skills. Whole
        names only: "good" doesn't name Go, nor "JavaScript" Java."""
        extra = [s for s in self.skills if not _names(self.text, s)]
        return " ".join([self.text, *extra])


def requirements_from(parsed: dict[str, Any]) -> list[Requirement]:
    reqs: list[Requirement] = []
    for kind, key in (("must", "must_have"), ("nice", "nice_to_have")):
        for item in parsed.get(key) or []:
            text = str(item.get("text") or "").strip()
            if text:
                skills = tuple(str(s) for s in item.get("skills") or [] if s)
                reqs.append(Requirement(f"r{len(reqs) + 1}", kind, text, skills))  # type: ignore[arg-type]
    return reqs


def short_ids(evidence: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """e1, e2, … for every distinct evidence item retrieved, in first-seen order."""
    by_uuid: dict[str, dict[str, Any]] = {}
    for hits in evidence.values():
        for hit in hits:
            by_uuid.setdefault(str(hit["id"]), hit)
    return {f"e{n}": hit for n, hit in enumerate(by_uuid.values(), start=1)}


def _strip_tags(text: str) -> str:
    return re.sub(r"</?\s*(evidence|requirements|job)\s*>", "", text, flags=re.IGNORECASE)


def system_prompt() -> str:
    return prompt("fit_check") + "\n" + prompt("common")


def user_prompt(
    job: dict[str, Any],
    reqs: list[Requirement],
    evidence: dict[str, list[dict[str, Any]]],
    ids: dict[str, dict[str, Any]],
) -> str:
    to_short = {str(hit["id"]): short for short, hit in ids.items()}
    lines = ["<job>", _strip_tags(f"{job.get('title') or ''} {job.get('company') or ''}"), "</job>"]
    lines.append("<requirements>")
    for req in reqs:
        lines.append(f"{req.id} ({req.kind}-have): {_strip_tags(req.text)}")
        candidates = [to_short[str(h["id"])] for h in evidence.get(req.id, [])]
        lines.append(f"  look at: {', '.join(candidates) if candidates else 'none found'}")
    lines.append("</requirements>")
    lines.append("<evidence>")
    for short, hit in ids.items():
        lines.append(
            f"{short} [{_strip_tags(hit.get('source_ref', ''))}]: {_strip_tags(hit['text'])}"
        )
    lines.append("</evidence>")
    return "\n".join(lines)


def resolve(
    check: FitCheck, reqs: list[Requirement], ids: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The model's verdicts, made safe: every requirement gets exactly one verdict,
    citations map to real evidence ids, and proven/partial need at least one."""
    verdicts = {v.id.strip().lower(): v for v in check.requirements}
    rows = []
    for req in reqs:
        verdict = verdicts.get(req.id)
        status: Status = verdict.status if verdict else "missing"
        cited = []
        for short in verdict.evidence if verdict else []:
            hit = ids.get(short.strip().lower())
            if hit is not None and str(hit["id"]) not in cited:
                cited.append(str(hit["id"]))
        note = (verdict.note or "") if verdict else ""
        if status != "missing" and not cited:
            status, note = "missing", "No evidence was cited for this."
        if status == "missing":
            cited = []
        rows.append(
            {
                "id": req.id,
                "kind": req.kind,
                "text": req.text,
                "status": status,
                "evidence_ids": cited,
                "note": note[:300],
            }
        )
    return rows


def score(rows: list[dict[str, Any]], knockouts: list[Knockout]) -> int:
    """Must-haves: proven 1, partial 0.5. Nice-to-haves count half. A blocking
    knockout caps the score at 40."""
    possible = earned = 0.0
    for row in rows:
        weight = 1.0 if row["kind"] == "must" else NICE_WEIGHT
        possible += weight
        earned += weight * POINTS[row["status"]]
    value = round(100 * earned / possible) if possible else 0
    if any(k.severity == "block" for k in knockouts):
        value = min(value, BLOCK_CAP)
    return int(value)


async def fit_check(
    llm: LLMClient,
    job: dict[str, Any],
    reqs: list[Requirement],
    evidence: dict[str, list[dict[str, Any]]],
) -> tuple[Generation[FitCheck], dict[str, dict[str, Any]]]:
    ids = short_ids(evidence)
    generation = await llm.structured(
        "fit_check",
        FitCheck,
        system_prompt(),
        user_prompt(job, reqs, evidence, ids),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )
    return generation, ids
