# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The critic (spec 3.6 node 8): plain code, no model.

- coverage = proven must-haves the resume mentions ÷ proven must-haves (target ≥ 0.9);
- bullet budget: ≤ 8 per job, ≤ 6 per project or other entry (open source and the
  like), ≤ 8 projects, ≤ 15 other entries, ≤ 40 bullets, ≤ 180 characters each. These
  only stop runaway resumes: every entry and bullet is kept (delta 2026-12-08), and the
  PDF tightens its layout, then drops the lowest-ranked bullets, to fit one page;
- every bullet starts with an action verb, has no first person, and isn't a near
  duplicate of another.

A proven must-have counts as mentioned when the resume cites one of its evidence items,
or names one of its tech terms. If its evidence can't appear as a bullet at all (a
GitHub PR, a skills line), missing it doesn't fail the critic: no redraft could fix it.
"""

import re
from typing import Any

from ..resumes.content import all_text, items, iter_bullets, normalize, word_set
from .terms import canonical_term, terms_in

MAX_BULLETS = {"experience": 8, "projects": 6, "other": 6}
MAX_PROJECTS = 8
MAX_OTHER = 15
MAX_TOTAL_BULLETS = 40
MAX_BULLET_CHARS = 180
COVERAGE_TARGET = 0.9
DUPLICATE_OVERLAP = 0.8

# "I" isn't one in "Phase I", "I/O" or "I-beam", nor a capital "My" inside a line, which
# is part of a name ("Shipped the My Notes app").
_FIRST_PERSON = re.compile(
    r"(?<!\b[Pp]hase )(?<!\b[Tt]ype )(?<!\b[Cc]lass )(?<!\b[Pp]art )(?<!\b[Ll]evel )"
    r"(?<!\b[Tt]ier )(?<!\b[Ss]tage )(?<!\b[Gg]rade )(?<!\bWar )(?<!\bPhysics )"
    r"(?<!\bChemistry )(?<!\bCalculus )(?<!\bMathematics )\bI\b(?![/-])"
    r"|\b(?:me|my|mine|we|our|ours|us)\b"
    r"|(?:^|[.!?;:]\s)(?:Me|My|We|Our|Ours)\b"
)

# Base forms and irregular past forms. Any other word ending in -ed also counts.
_VERBS = """
    accelerate achieve adapt add administer analyse analyze architect assemble assess
    audit automate balance beat began benchmark boost bring broke brought build built
    centralise centralize champion chose
    clean coach code collaborate compile compose configure consolidate construct
    contribute convert coordinate create cut dealt debug decrease define deliver deploy
    design detect develop devise diagnose did direct document double dove draft drew drive
    drove eliminate
    enable engineer enhance establish evaluate expand experiment extend extract
    facilitate fed fix forecast formalise formalize found gather gave generate grew grow
    guide halve handle harden held hid hit identify implement improve increase index initiate
    innovate install instrument integrate introduce investigate kept laid launch lead led learn
    lower made maintain manage map mentor merge met migrate model modernise modernize monitor
    negotiate onboard operate optimise optimize orchestrate organise organize overcame oversaw
    oversee own paid parallelise parallelize partner pilot plan port present prioritise prioritize
    process produce profile program prototype publish put raise ran rebuild rebuilt
    recommend redesign reduce refactor release remove replace report research resolve
    restructure rethought revamp review rewrite rewrote run saw scale schedule scope secure
    sent set ship shrank shrunk simplify slash sold solve sought spearhead sped speed split
    spoke spun standardise standardize stood streamline
    strengthen supervise support taught teach test tied took track train transform translate
    triage troubleshoot tune undertook unify upgrade use used validate verify visualise visualize
    win won write wrote
    """
ACTION_VERBS = frozenset(_VERBS.split())
_PREFIX = re.compile(r"^\W*(?:co|re|pre|auto)-(?=[a-z])", re.I)  # "Co-founded", "Re-architected"
_VERB = r"[A-Za-z]+(?:-[A-Za-z]+)*"
# What may come before the verb: "Successfully migrated", "End-to-end tested", "A/B tested".
_BEFORE_VERB = re.compile(
    rf"^\W*(?:[a-z]+(?:-[a-z]+)*ly|also|then|[a-z]+(?:[-/][a-z]+)+)\s+(?={_VERB})", re.I
)


def starts_with_action_verb(text: str) -> bool:
    for start in (text, _BEFORE_VERB.sub("", text)):
        word = re.search(_VERB, _PREFIX.sub("", start))
        # "Fine-tuned" and "Load-tested" are verbs too.
        parts = word.group().casefold().split("-") if word else [""]
        if any(
            part in ACTION_VERBS or (len(part) > 4 and part.endswith("ed"))
            for part in (parts[0], parts[-1])
        ):
            return True
    return False


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _requirement_terms(row: dict[str, Any]) -> set[str]:
    found = terms_in(row.get("text") or "")
    for skill in row.get("skills") or []:
        canonical = canonical_term(str(skill))
        if canonical:
            found.add(canonical)
    return found


def critique(
    content: dict[str, Any],
    proven_musts: list[dict[str, Any]],
    bullet_evidence_ids: set[str],
) -> dict[str, Any]:
    """`proven_musts`: fit rows (id, text, evidence_ids, skills) of proven must-haves.
    `bullet_evidence_ids`: evidence ids that are resume bullets of some entry."""
    cited = {i for _, _, b in iter_bullets(content) for i in b.get("evidence_ids") or []}
    resume_terms = terms_in(all_text(content), any_case=True)
    missing = []
    for row in proven_musts:
        evidence = set(row.get("evidence_ids") or [])
        if evidence & cited or _requirement_terms(row) & resume_terms:
            continue
        missing.append(
            {
                "id": row["id"],
                "text": row.get("text", ""),
                "evidence_ids": sorted(evidence & bullet_evidence_ids),
            }
        )
    proven = len(proven_musts)
    coverage = (proven - len(missing)) / proven if proven else 1.0
    fixable = [m for m in missing if m["evidence_ids"]]

    budget = []
    projects = items(content, "projects")
    if len(projects) > MAX_PROJECTS:
        budget.append(f"{len(projects)} projects; keep at most {MAX_PROJECTS}.")
    other = items(content, "other")
    if len(other) > MAX_OTHER:
        budget.append(f"{len(other)} other entries; keep at most {MAX_OTHER}.")
    total = 0
    for kind in MAX_BULLETS:
        for item in items(content, kind):
            count = len(item.get("bullets") or [])
            total += count
            limit = MAX_BULLETS[kind]
            if count > limit:
                name = item.get("title") or item.get("name") or "an entry"
                budget.append(f"{count} bullets under {name}; keep at most {limit}.")
    if total > MAX_TOTAL_BULLETS:
        budget.append(f"{total} bullets in all; keep at most {MAX_TOTAL_BULLETS}.")

    style = []
    seen: list[tuple[str, set[str]]] = []
    for _, _, bullet in iter_bullets(content):
        text = normalize(bullet["text"])
        if len(text) > MAX_BULLET_CHARS:
            style.append(
                {"bullet": bullet["id"], "problem": f"Longer than {MAX_BULLET_CHARS} characters."}
            )
        if not starts_with_action_verb(text):
            style.append({"bullet": bullet["id"], "problem": "Doesn't start with an action verb."})
        if _FIRST_PERSON.search(text):
            style.append({"bullet": bullet["id"], "problem": "Uses the first person."})
        words = word_set(text)
        for other_id, other_words in seen:
            if len(words) >= 4 and _overlap(words, other_words) >= DUPLICATE_OVERLAP:
                style.append({"bullet": bullet["id"], "problem": f"Repeats {other_id}."})
                break
        seen.append((bullet["id"], words))

    passed = not budget and not style and (coverage >= COVERAGE_TARGET or not fixable)
    return {
        "coverage": round(coverage, 3),
        "proven_musts": proven,
        "missing": missing,
        "budget": budget,
        "style": style,
        "passed": passed,
    }
