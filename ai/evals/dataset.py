# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The eval datasets: synthetic candidates (resumes.yaml) and job posts with hand labels
(jobs.yaml). A private folder with the same two files (gitignored) can be passed
instead, for testing with a real resume that never enters the public repo."""

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from shortlist_ai.jobs.knockouts import ProfileFacts
from shortlist_ai.outreach.drafts import Sender
from shortlist_ai.resumes.store import Header

DATA = Path(__file__).resolve().parent / "data"
_IDS = uuid.UUID("5b0e1f0a-0000-4000-8000-000000000000")  # namespace for stable ids


@dataclass(frozen=True)
class Persona:
    key: str
    facts: ProfileFacts
    material: dict[str, Any]
    header: Header
    sender: Sender

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return self.material["evidence"]


@dataclass(frozen=True)
class JobCase:
    id: str
    persona: str
    text: str
    category: str
    quick: bool = False
    trap: str = ""
    knockouts: frozenset[str] = frozenset()
    knockouts_optional: frozenset[str] = frozenset()
    must_skills: tuple[str, ...] = ()
    injected: tuple[str, ...] = ()


@dataclass(frozen=True)
class Dataset:
    personas: dict[str, Persona]
    jobs: list[JobCase] = field(default_factory=list)

    def suite(self, name: str) -> list[JobCase]:
        return [j for j in self.jobs if j.quick] if name == "quick" else list(self.jobs)


def _id(*parts: str) -> str:
    return str(uuid.uuid5(_IDS, ":".join(parts)))


def material(raw: dict[str, Any]) -> dict[str, Any]:
    """resumes/store.py material() shape: experience then projects as entries x1…, their
    bullets as evidence e1… in resume order, then the skills line and achievements."""
    key = raw["key"]
    entries: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []

    def add(text: str, ref: str, entry_id: str | None) -> str:
        short = f"e{len(evidence) + 1}"
        evidence.append(
            {
                "short": short,
                "id": _id(key, short),
                "entry_id": entry_id,
                "source_ref": ref,
                "text": " ".join(str(text).split()),
            }
        )
        return short

    for kind, section, label in (
        ("experience", "experience", "Experience"),
        ("projects", "projects", "Projects"),
    ):
        for item in raw.get(section) or []:
            short = f"x{len(entries) + 1}"
            entry_id = _id(key, short)
            name = item.get("org") or item["title"]
            bullets = [add(b, f"{label} › {name}", entry_id) for b in item["bullets"]]  # noqa: RUF001 (web's source_ref format)
            entries.append(
                {
                    "short": short,
                    "id": entry_id,
                    "kind": kind,
                    "org": item.get("org", ""),
                    "title": item["title"],
                    "location": item.get("location", ""),
                    "start": item.get("start", ""),
                    "end": item.get("end", ""),
                    "tech": list(item.get("tech") or []),
                    "url": item.get("url", ""),
                    "bullets": bullets,
                }
            )
    skills = [str(s) for s in raw.get("skills") or []]
    if skills:
        add("Skills: " + ", ".join(skills), "Skills", None)
    achievements = [" ".join(str(a).split()) for a in raw.get("achievements") or []]
    for line in achievements:
        add(line, "Achievements", None)
    return {
        "entries": entries,
        "evidence": evidence,
        "education": [dict(e) for e in raw.get("education") or []],
        "achievements": achievements,
        "skills": skills,
    }


def persona(raw: dict[str, Any]) -> Persona:
    return Persona(
        key=raw["key"],
        facts=ProfileFacts(
            years_experience=float(raw.get("years_experience") or 0),
            city=raw.get("city", ""),
            degree=raw.get("degree", ""),
        ),
        material=material(raw),
        header=Header(name=raw["name"], city=raw.get("city", "")),
        sender=Sender(name=raw["name"], brief=raw.get("brief", "")),
    )


def job(raw: dict[str, Any]) -> JobCase:
    return JobCase(
        id=raw["id"],
        persona=raw["persona"],
        text=str(raw["text"]).strip(),
        category=raw.get("category", ""),
        quick=bool(raw.get("quick")),
        trap=raw.get("trap") or "",
        knockouts=frozenset(raw.get("knockouts") or []),
        knockouts_optional=frozenset(raw.get("knockouts_optional") or []),
        must_skills=tuple(raw.get("must_skills") or []),
        injected=tuple(raw.get("injected") or []),
    )


def load(folder: Path = DATA) -> Dataset:
    resumes = yaml.safe_load((folder / "resumes.yaml").read_text(encoding="utf-8"))
    jobs = yaml.safe_load((folder / "jobs.yaml").read_text(encoding="utf-8"))
    personas = {p.key: p for p in (persona(r) for r in resumes)}
    cases = [job(j) for j in jobs]
    unknown = sorted({c.persona for c in cases} - personas.keys())
    if unknown:
        raise ValueError(f"jobs.yaml names candidates resumes.yaml doesn't have: {unknown}")
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("jobs.yaml has duplicate ids")
    return Dataset(personas=personas, jobs=cases)
