# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Resume drafting (spec 3.6 node 6, Appendix D).

The model sees short ids: entries x1, x2, … and evidence e1, e2, …. It returns the
entries and each entry's own bullets (by evidence id) in order of relevance to the job,
how to word them (null keeps the original), and an ordered skills list. It never writes
org names, titles or dates: `resolve()` copies those from the user's entries.

`resolve()` keeps every entry and bullet, in the resume's order (delta 2026-12-08), and
makes the output safe: unknown ids are dropped, a bullet must come from its own entry,
and every bullet cites at least the evidence it started from.
"""

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ...llm import Generation, LLMClient
from ...profile.extract import prompt
from ...resumes.content import iter_bullets, renumber, same_wording

MAX_OUTPUT_TOKENS = 6144
MAX_SKILLS = 60
# A reworded line over this isn't used, unless the user's own is longer still: cut, it
# would end half-way. The critic flags > 180.
MAX_BULLET_CHARS = 300
_LINK = re.compile(r"\[URL_\d+\]")  # a masked link, put back in the PDF


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class DraftBullet(_Strict):
    source: str = Field(description="Evidence id of the entry's own bullet this is based on.")
    text: str | None = Field(
        default=None, description="The bullet as it should read. Null keeps the original."
    )
    cites: list[str] = Field(
        default_factory=list, description="Other evidence ids that support this bullet."
    )


class DraftEntry(_Strict):
    id: str = Field(description="Entry id, for example x1.")
    bullets: list[DraftBullet]


class Draft(_Strict):
    entries: list[DraftEntry] = Field(description="Entries to include, most relevant first.")
    skills: list[str] = Field(description="Skills section, most relevant to the job first.")


def _strip_tags(text: str) -> str:
    return re.sub(
        r"</?\s*(job|requirements|entries|evidence|skills|feedback)\s*>", "", text, flags=re.I
    )


def system_prompt() -> str:
    return prompt("resume_drafting") + "\n" + prompt("common")


def user_prompt(
    job: dict[str, Any],
    fit_rows: list[dict[str, Any]],
    material: dict[str, Any],
    feedback: list[str],
) -> str:
    to_short = {e["id"]: e["short"] for e in material["evidence"]}
    texts = {e["short"]: e for e in material["evidence"]}
    lines = ["<job>", _strip_tags(f"{job.get('title') or ''} at {job.get('company') or ''}")]
    lines += ["</job>", "<requirements>"]
    for row in fit_rows:
        cited = ", ".join(to_short[i] for i in row.get("evidence_ids") or [] if i in to_short)
        status = row["status"] + (f" by {cited}" if cited else "")
        lines.append(f"{row['id']} ({row['kind']}-have, {status}): {_strip_tags(row['text'])}")
    lines += ["</requirements>", "<entries>"]
    for entry in material["entries"]:
        kind = entry["kind"]
        if kind == "projects":
            tech = f" ({', '.join(entry['tech'])})" if entry["tech"] else ""
            name = f"{entry['title']}{tech}"
        else:
            name = f"{entry['title']}, {entry['org']}".strip(", ")
        if kind == "other":
            kind = f"other ({entry.get('section') or 'Other'})"
        lines.append(f"{entry['short']} {kind}: {_strip_tags(name)}")
        for short in entry["bullets"]:
            lines.append(f"  {short}: {_strip_tags(texts[short]['text'])}")
    lines += ["</entries>", "<evidence>"]
    in_entries = {s for entry in material["entries"] for s in entry["bullets"]}
    for item in material["evidence"]:
        if item["short"] not in in_entries:
            source = _strip_tags(item["source_ref"])
            lines.append(f"{item['short']} [{source}]: {_strip_tags(item['text'])}")
    lines += ["</evidence>", "<skills>", _strip_tags(", ".join(material["skills"])), "</skills>"]
    if feedback:
        lines += ["<feedback>", *(_strip_tags(f) for f in feedback), "</feedback>"]
    return "\n".join(lines)


async def draft(
    llm: LLMClient,
    job: dict[str, Any],
    fit_rows: list[dict[str, Any]],
    material: dict[str, Any],
    feedback: list[str],
) -> Generation[Draft]:
    return await llm.structured(
        "draft_resume",
        Draft,
        system_prompt(),
        user_prompt(job, fit_rows, material, feedback),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )


def resolve(output: Draft, material: dict[str, Any]) -> dict[str, Any]:
    """The model's choices → resume content (see resumes/content.py).

    Every entry and every bullet of the resume is kept, in the resume's own order. The
    model's order becomes each bullet's rank (what goes first if the page is full);
    bullets it left out come after, keep their own wording, and rank last."""
    evidence = {e["short"]: e for e in material["evidence"]}
    entries = {e["short"]: e for e in material["entries"]}
    picked: dict[str, dict[str, DraftBullet]] = {}
    rank: dict[str, int] = {}
    for chosen in output.entries:
        short = chosen.id.strip().lower()
        entry = entries.get(short)
        if entry is None or short in picked:
            continue
        picks = picked[short] = {}
        for b in chosen.bullets:
            source = b.source.strip().lower()
            if source not in entry["bullets"] or source in picks:
                continue  # bullets come only from the entry's own lines, once each
            picks[source] = b
            rank[source] = len(rank)

    experience: list[dict[str, Any]] = []
    projects: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for entry in material["entries"]:
        picks = picked.get(entry["short"], {})
        bullets = []
        for source in entry["bullets"]:
            original = evidence[source]["text"]
            pick = picks.get(source)
            text = original
            cited = [evidence[source]["id"]]
            links_seen = set(_LINK.findall(original))
            if pick is not None:
                text = " ".join((pick.text or "").split())
                if not text or len(text) > max(MAX_BULLET_CHARS, len(original)):
                    text = original
                for extra in pick.cites:
                    item = evidence.get(extra.strip().lower())
                    if item is not None and item["id"] not in cited:
                        cited.append(item["id"])
                        links_seen.update(_LINK.findall(item["text"]))
                found = set(_LINK.findall(text))
                if not (set(_LINK.findall(original)) <= found <= links_seen):
                    text = original  # it lost a link, or made one up
            if source not in rank:
                rank[source] = len(rank)
            bullets.append(
                {
                    "id": "",
                    "text": text,
                    "evidence_ids": cited,
                    "source_id": evidence[source]["id"],
                    "original_text": original,
                    "change": "none" if same_wording(text, original) else "edited",
                    "note": "",
                    "rank": rank[source],
                }
            )
        links = entry.get("links") or ([entry["url"]] if entry["url"] else [])
        if entry["kind"] == "experience":
            experience.append(
                {
                    "entry_id": entry["id"],
                    "org": entry["org"],
                    "title": entry["title"],
                    "location": entry["location"],
                    "start": entry["start"],
                    "end": entry["end"],
                    "bullets": bullets,
                }
            )
        elif entry["kind"] == "other":
            other.append(
                {
                    "entry_id": entry["id"],
                    "section": entry.get("section") or "",
                    "title": entry["title"],
                    "org": entry["org"],
                    "start": entry["start"],
                    "end": entry["end"],
                    "links": links,
                    "bullets": bullets,
                }
            )
        else:
            projects.append(
                {
                    "entry_id": entry["id"],
                    "name": entry["title"],
                    "tech": entry["tech"],
                    "url": entry["url"],
                    "links": links,
                    "start": entry.get("start") or "",
                    "end": entry.get("end") or "",
                    "bullets": bullets,
                }
            )
    skills: list[str] = []
    for skill in [*output.skills, *material["skills"]]:  # the model's order, then the rest
        name = " ".join(skill.split())[:60]
        if name and name.casefold() not in {s.casefold() for s in skills}:
            skills.append(name)
    content = {
        "sections": [
            {"kind": "experience", "items": experience},
            {"kind": "projects", "items": projects},
            {"kind": "other", "items": other},
        ],
        "education": material["education"],
        "skills": skills[:MAX_SKILLS],
        "skill_lines": list(material.get("skill_lines") or []),
        "achievements": material["achievements"],
    }
    renumber(content)
    return content


def original_content(material: dict[str, Any]) -> dict[str, Any]:
    """Every entry with its bullets word for word: the fallback when a draft comes back
    with no usable bullets (the budget is applied later, by review.settle)."""
    entries = [
        DraftEntry(id=e["short"], bullets=[DraftBullet(source=s) for s in e["bullets"]])
        for e in material["entries"]
    ]
    return resolve(Draft(entries=entries, skills=material["skills"]), material)


def redraft_count(
    content: dict[str, Any], verification: dict[str, Any], critic: dict[str, Any]
) -> int:
    """Problems only another draft can fix: reworded lines the evidence doesn't back
    (the review would put the original back), style problems, and proven must-haves
    left out that have a line to show them. Unsupported skills and lists over budget
    don't count: review.settle drops those without another model call."""
    found = verification.get("bullets") or {}
    reworded = sum(
        1
        for _, _, bullet in iter_bullets(content)
        if bullet["change"] != "none" and (found.get(bullet["id"]) or {}).get("problems")
    )
    missing = sum(1 for m in critic.get("missing") or [] if m["evidence_ids"])
    return reworded + len(critic.get("style") or []) + missing


def feedback_lines(
    content: dict[str, Any],
    verification: dict[str, Any],
    critic: dict[str, Any],
    material: dict[str, Any],
) -> list[str]:
    """What to fix, in terms the model knows (its own ids), for the redraft."""
    to_short = {e["id"]: e["short"] for e in material["evidence"]}
    by_id = {}
    for section in content["sections"]:
        for item in section["items"]:
            for bullet in item["bullets"]:
                by_id[bullet["id"]] = bullet
    lines = []
    for bullet_id, found in (verification.get("bullets") or {}).items():
        bullet = by_id.get(bullet_id)
        if bullet is None or not found.get("problems"):
            continue
        source = to_short.get(bullet["source_id"], "?")
        problems = " ".join(found["problems"])
        lines.append(f'The bullet from {source} ("{bullet["text"]}"): {problems}')
    for skill in verification.get("skills_unsupported") or []:
        lines.append(f"Skill \"{skill}\" isn't in the candidate's skills or evidence.")
    for missing in critic.get("missing") or []:
        ids = ", ".join(to_short[i] for i in missing["evidence_ids"] if i in to_short)
        if ids:
            lines.append(f"{missing['id']} is proven but not in the resume; use {ids}.")
    lines.extend(critic.get("budget") or [])
    for found in critic.get("style") or []:
        bullet = by_id.get(found["bullet"])
        if bullet is not None:
            source = to_short.get(bullet["source_id"], "?")
            lines.append(f"The bullet from {source}: {found['problem']}")
    return lines
