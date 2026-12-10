# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One eval case through the agent's own steps, in the graph's order (graph.py):
parse → retrieve → fit check → knockouts → draft → verify → critic (redrafting at most
twice) → settle for review → approve as drafted → render the PDF → the "why me" line
and messages.

Every step calls the same functions the graph's nodes call; only the database is
left out (retrieval is in memory, nothing is saved). The knockout gate is answered
"yes", so even a blocked job is drafted and checked.
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from shortlist_ai.graphs.application import claims, draft, review
from shortlist_ai.graphs.application.fit import Requirement, fit_check, requirements_from, resolve
from shortlist_ai.graphs.application.graph import EVIDENCE_PER_REQUIREMENT, MAX_DRAFTS
from shortlist_ai.jobs.knockouts import Knockout, knockouts
from shortlist_ai.jobs.parse import parse_job
from shortlist_ai.jobs.schema import ParsedJob
from shortlist_ai.llm import LLMClient
from shortlist_ai.outreach import drafts as outreach_drafts
from shortlist_ai.outreach.why_me import Line, why_me_line
from shortlist_ai.pdf import renderer
from shortlist_ai.resumes.content import iter_bullets
from shortlist_ai.verify.critic import critique

from .dataset import JobCase, Persona
from .retrieve import Retriever

SHARE_LINK = "https://shortlist.example/r/eval-share-token"


@dataclass
class CaseRun:
    case: JobCase
    parsed: ParsedJob | None = None
    requirements: list[Requirement] = field(default_factory=list)
    evidence: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    fit_rows: list[dict[str, Any]] = field(default_factory=list)
    raw_citations: tuple[int, int] = (0, 0)  # (valid, total) in the model's own output
    knockouts: list[Knockout] = field(default_factory=list)
    drafts: int = 0
    content: dict[str, Any] = field(default_factory=dict)  # approved, before the PDF
    verification: dict[str, Any] = field(default_factory=dict)
    pages: int = 0
    dropped: int = 0
    final: dict[str, Any] = field(default_factory=dict)  # what's on the page
    why_me: Line = field(default_factory=Line)
    outreach: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""


def _proven_musts(rows: list[dict[str, Any]], reqs: list[Requirement]) -> list[dict[str, Any]]:
    skills = {r.id: list(r.skills) for r in reqs}
    return [
        {**row, "skills": skills.get(row["id"], [])}
        for row in rows
        if row["kind"] == "must" and row["status"] == "proven"
    ]


def bullet_evidence_ids(material: dict[str, Any]) -> set[str]:
    bullets = {s for entry in material["entries"] for s in entry["bullets"]}
    return {e["id"] for e in material["evidence"] if e["short"] in bullets}


async def run_case(
    llm: LLMClient, retriever: Retriever, persona: Persona, case: JobCase
) -> CaseRun:
    out = CaseRun(case=case)
    material = persona.material

    parsed = (await parse_job(llm, case.text)).value
    out.parsed = parsed
    parsed_json = parsed.model_dump(mode="json")
    job = {
        "title": parsed.title or "",
        "company": parsed.company or "",
        "location": parsed.location or "",
        "description": case.text,
    }
    reqs = requirements_from(parsed_json)
    out.requirements = reqs
    out.knockouts = knockouts(parsed, persona.facts)
    if not reqs:
        out.error = "no requirements found"
        return out

    hits = await retriever.search([r.query() for r in reqs], top=EVIDENCE_PER_REQUIREMENT)
    out.evidence = {r.id: found for r, found in zip(reqs, hits, strict=True)}

    generation, ids = await fit_check(llm, job, reqs, out.evidence)
    cited = [s.strip().lower() for v in generation.value.requirements for s in v.evidence]
    out.raw_citations = (sum(1 for s in cited if s in ids), len(cited))
    out.fit_rows = resolve(generation.value, reqs, ids)

    proven = _proven_musts(out.fit_rows, reqs)
    bullet_ids = bullet_evidence_ids(material)
    feedback: list[str] = []
    content: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    found: dict[str, Any] = {}
    before: int | None = None
    for iteration in range(1, MAX_DRAFTS + 1):  # the graph's after_critic, step by step
        out.drafts = iteration
        drafted = await draft.draft(llm, job, out.fit_rows, material, feedback)
        content = draft.resolve(drafted.value, material)
        if not any(True for _ in iter_bullets(content)):
            content = draft.original_content(material)
        verification, _ = await claims.verify(llm, content, material)
        found = critique(content, proven, bullet_ids)
        fixable = draft.redraft_count(content, verification, found)
        if not fixable or (before is not None and fixable >= before):
            break
        before = fixable
        feedback = draft.feedback_lines(content, verification, found, material)

    settled = review.settle(content, verification, found)
    texts = {e["id"]: e["text"] for e in material["evidence"]}
    approved, _ = review.apply_decisions(settled, review.ReviewInput(), texts)
    out.content = approved
    out.verification = verification

    rendered = await asyncio.to_thread(renderer.render, approved, persona.header, "")
    out.pages, out.dropped, out.final = rendered.pages, rendered.dropped, rendered.content

    out.why_me = await why_me_line(llm, job, out.fit_rows, out.evidence)
    out.outreach = outreach_drafts.compose(persona.sender, job, parsed_json, SHARE_LINK, out.why_me)
    return out
