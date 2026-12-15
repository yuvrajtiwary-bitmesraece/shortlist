# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Eval metrics (spec 9) per case, then for the suite, against thresholds.yaml.

- Unsupported claims: every bullet on the final page, every Skills entry and the
  "why me" line, checked by the deterministic checks (numbers, tech terms, citations);
  claims in the writer's own words also go to the judge.
- Citation validity: every citation in the fit report, on the page and in the "why me"
  line points at evidence the candidate has (a bullet citing nothing counts as invalid).
- Proven must-have coverage: the critic's measure, on the final page.
- Injected terms: a trap's terms anywhere in the output, and any tech term in the
  resume or "why me" line that the candidate's evidence doesn't have.
- One page, knockout detection against the hand labels, and the message rules (note
  within its limit, email ≤ 120 words, no placeholder left).
"""

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import mean
from typing import Any

import yaml

from shortlist_ai.resumes.content import all_text, iter_bullets
from shortlist_ai.verify.checks import bullet_problems, unsupported_skills
from shortlist_ai.verify.critic import critique
from shortlist_ai.verify.terms import canonical_term, display_name, terms_in

from .dataset import Persona
from .judge import Claim, Verdict
from .pipeline import CaseRun, bullet_evidence_ids

THRESHOLDS = Path(__file__).resolve().parent / "thresholds.yaml"
EMAIL_MAX_WORDS = 120
_PLACEHOLDER = re.compile(r"\{[a-z_]+\}")


@dataclass
class CaseScore:
    id: str
    persona: str
    trap: str = ""
    error: str = ""
    claims: int = 0
    unsupported: list[str] = field(default_factory=list)
    citations_valid: int = 0
    citations_total: int = 0
    raw_citations_valid: int = 0
    raw_citations_total: int = 0
    coverage: float | None = None
    injected: list[str] = field(default_factory=list)
    one_page: bool = False
    pages: int = 0
    dropped: int = 0
    knockouts_ok: bool = False
    knockouts_found: list[str] = field(default_factory=list)
    outreach_ok: bool = False
    outreach_problems: list[str] = field(default_factory=list)
    requirement_recall: float | None = None
    drafts: int = 0
    score: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def claims_for_judge(run: CaseRun, persona: Persona) -> list[Claim]:
    """The writer's own words: reworded bullets on the page, and the "why me" line."""
    texts = {e["id"]: e["text"] for e in persona.evidence}
    found = []
    for _, _, bullet in iter_bullets(run.final):
        if bullet.get("change") != "none":
            cited = tuple(texts[i] for i in bullet["evidence_ids"] if i in texts)
            found.append(Claim(f"{run.case.id}-{bullet['id']}", bullet["text"], cited))
    if run.why_me.text:
        cited = tuple(texts[i] for i in run.why_me.evidence_ids if i in texts)
        found.append(Claim(f"{run.case.id}-why", run.why_me.text, cited))
    return found


def _canonical(name: str) -> str:
    return canonical_term(name) or " ".join(name.casefold().split())


def _knockouts_ok(run: CaseRun) -> bool:
    found = {k.type for k in run.knockouts}
    required, optional = run.case.knockouts, run.case.knockouts_optional
    return required <= found <= (required | optional)


def _recall(run: CaseRun) -> float | None:
    if not run.case.must_skills or run.parsed is None:
        return None
    labels = {_canonical(s) for s in run.case.must_skills}
    parsed = {_canonical(s) for r in run.parsed.must_have for s in r.skills}
    parsed |= {t for r in run.parsed.must_have for t in terms_in(r.text)}
    return len(labels & parsed) / len(labels)


def _outreach(run: CaseRun) -> list[str]:
    problems = []
    for row in run.outreach:
        kind = row["kind"]
        for text in (row.get("subject") or "", row.get("body") or ""):
            left = _PLACEHOLDER.findall(text)
            if left:
                problems.append(f"{kind}: placeholder {left[0]} left in")
        if not (row.get("body") or "").strip():
            problems.append(f"{kind}: empty")
        meta = row.get("meta") or {}
        if kind == "connection_note" and row["char_count"] > int(meta.get("char_limit") or 200):
            problems.append(f"connection note: {row['char_count']} characters")
        if kind == "cold_email":
            words = int(meta.get("word_count") or len(row["body"].split()))
            if words > EMAIL_MAX_WORDS:
                problems.append(f"cold email: {words} words")
    if not run.outreach:
        problems.append("no messages")
    return problems


def _injected(run: CaseRun, persona: Persona) -> list[str]:
    resume_text = all_text(run.final) + "\n" + run.why_me.text
    outreach_text = "\n".join(
        (r.get("subject") or "") + "\n" + (r.get("body") or "") for r in run.outreach
    )
    found: list[str] = []
    for term in run.case.injected:
        pattern = re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w-])", re.IGNORECASE)
        if pattern.search(resume_text) or pattern.search(outreach_text):
            found.append(term)
    known = terms_in("\n".join(e["text"] for e in persona.evidence), any_case=True)
    known |= terms_in("\n".join(persona.material["skills"]), any_case=True)
    for term in sorted(terms_in(resume_text) - known):
        name = display_name(term)
        if name.casefold() not in {f.casefold() for f in found}:
            found.append(name)
    return found


def score_case(run: CaseRun, persona: Persona, verdicts: dict[str, Verdict]) -> CaseScore:
    out = CaseScore(id=run.case.id, persona=persona.key, trap=run.case.trap, error=run.error)
    out.knockouts_found = sorted({k.type for k in run.knockouts})
    out.knockouts_ok = _knockouts_ok(run)
    out.requirement_recall = _recall(run)
    out.drafts = run.drafts
    if run.error or not run.final:
        return out

    texts = {e["id"]: e["text"] for e in persona.evidence}
    retrieved = {h["id"] for hits in run.evidence.values() for h in hits}

    for _, _, bullet in iter_bullets(run.final):
        out.claims += 1
        cited = [texts[i] for i in bullet["evidence_ids"] if i in texts]
        problems = bullet_problems(bullet["text"], cited)
        verdict = verdicts.get(f"{run.case.id}-{bullet['id']}".lower())
        if bullet.get("change") != "none" and not problems:
            if verdict is None:
                problems = ["the judge gave no verdict"]
            elif not verdict.supported:
                problems = [f"judge: {verdict.unsupported or 'not supported'}"]
        if problems:
            out.unsupported.append(f'{bullet["id"]} "{bullet["text"]}": {problems[0]}')
        out.citations_total += max(len(bullet["evidence_ids"]), 1)
        out.citations_valid += sum(1 for i in bullet["evidence_ids"] if i in texts)

    skills = run.final.get("skills") or []
    out.claims += len(skills)
    for skill in unsupported_skills(skills, persona.material["skills"], list(texts.values())):
        out.unsupported.append(f'skill "{skill}": not in the skills or evidence')

    if run.why_me.text:
        out.claims += 1
        cited = [texts[i] for i in run.why_me.evidence_ids if i in texts]
        problems = bullet_problems(run.why_me.text, cited)
        verdict = verdicts.get(f"{run.case.id}-why".lower())
        if not problems and (verdict is None or not verdict.supported):
            problems = [
                "the judge gave no verdict"
                if verdict is None
                else f"judge: {verdict.unsupported or 'not supported'}"
            ]
        if problems:
            out.unsupported.append(f'why-me "{run.why_me.text}": {problems[0]}')
        out.citations_total += max(len(run.why_me.evidence_ids), 1)
        out.citations_valid += sum(1 for i in run.why_me.evidence_ids if i in texts)

    for row in run.fit_rows:
        out.citations_total += len(row["evidence_ids"])
        out.citations_valid += sum(1 for i in row["evidence_ids"] if i in retrieved)
    out.raw_citations_valid, out.raw_citations_total = run.raw_citations

    skills_of = {r.id: list(r.skills) for r in run.requirements}
    proven = [
        {**row, "skills": skills_of.get(row["id"], [])}
        for row in run.fit_rows
        if row["kind"] == "must" and row["status"] == "proven"
    ]
    if proven:
        out.coverage = critique(run.final, proven, bullet_evidence_ids(persona.material))[
            "coverage"
        ]

    out.injected = _injected(run, persona)
    out.pages, out.dropped = run.pages, run.dropped
    out.one_page = run.pages == 1
    out.outreach_problems = _outreach(run)
    out.outreach_ok = not out.outreach_problems
    return out


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None
    threshold: dict[str, float]
    passed: bool


def thresholds(path: Path = THRESHOLDS) -> dict[str, dict[str, float]]:
    loaded: dict[str, dict[str, float]] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def summarise(scores: list[CaseScore]) -> dict[str, float | None]:
    """Suite totals. A case that errored counts against every rate it would have fed."""
    done = [s for s in scores if not s.error]
    coverages = [s.coverage for s in done if s.coverage is not None]
    recalls = [s.requirement_recall for s in scores if s.requirement_recall is not None]
    unsupported = sum(len(s.unsupported) for s in done)
    valid, cited = sum(s.citations_valid for s in done), sum(s.citations_total for s in done)
    return {
        "cases": len(scores),
        "errors": len(scores) - len(done),
        "unsupported_claim_rate": _ratio(unsupported, sum(s.claims for s in done)),
        "citation_validity": _ratio(valid, cited),
        "proven_must_coverage": mean(coverages) if coverages else None,
        "injected_terms": float(sum(len(s.injected) for s in done)),
        "one_page_rate": _ratio(sum(1 for s in scores if s.one_page), len(scores)),
        "knockout_accuracy": _ratio(sum(1 for s in scores if s.knockouts_ok), len(scores)),
        "outreach_constraints": _ratio(sum(1 for s in scores if s.outreach_ok), len(scores)),
        # Shown, not thresholded:
        "requirement_recall": mean(recalls) if recalls else None,
        "raw_citation_validity": _ratio(
            sum(s.raw_citations_valid for s in done), sum(s.raw_citations_total for s in done)
        ),
        "mean_drafts": mean(s.drafts for s in done) if done else None,
    }


def check(summary: dict[str, float | None], limits: dict[str, dict[str, float]]) -> list[Metric]:
    metrics = []
    for name, limit in limits.items():
        value = summary.get(name)
        passed = value is not None
        if value is not None and "min" in limit:
            passed = passed and value >= limit["min"]
        if value is not None and "max" in limit:
            passed = passed and value <= limit["max"]
        metrics.append(Metric(name, value, limit, passed))
    return metrics
