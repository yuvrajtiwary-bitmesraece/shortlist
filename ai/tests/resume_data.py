# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A made-up candidate's resume material (resumes/store.py `material()` shape), shared by
the Block 4 unit tests. It lines up with fake_replies/draft_resume.json: entries x1 and
x2, evidence e1-e5 as their bullets. No real person's details."""

import copy
from typing import Any

from shortlist_ai.resumes.store import Header

E = {f"e{n}": f"00000000-0000-7000-8000-00000000000{n}" for n in range(1, 8)}
X = {
    "x1": "00000000-0000-7000-8000-0000000000a1",
    "x2": "00000000-0000-7000-8000-0000000000a2",
}

_MATERIAL: dict[str, Any] = {
    "entries": [
        {
            "short": "x1",
            "id": X["x1"],
            "kind": "experience",
            "org": "Acme Payments",
            "title": "Backend Engineering Intern",
            "location": "Bengaluru",
            "start": "Jan 2025",
            "end": "Jun 2025",
            "tech": [],
            "url": "",
            "bullets": ["e1", "e2", "e3"],
        },
        {
            "short": "x2",
            "id": X["x2"],
            "kind": "projects",
            "org": "",
            "title": "Ledger CLI",
            "location": "",
            "start": "",
            "end": "",
            "tech": ["Python", "SQLite"],
            "url": "[URL_1]",
            "bullets": ["e4", "e5"],
        },
    ],
    "evidence": [
        {
            "short": "e1",
            "id": E["e1"],
            "entry_id": X["x1"],
            "source_ref": "Experience › Acme Payments",
            "text": "Built REST APIs in Django for the payments ledger serving 2,000 merchants",
        },
        {
            "short": "e2",
            "id": E["e2"],
            "entry_id": X["x1"],
            "source_ref": "Experience › Acme Payments",
            "text": (
                "Cut p95 latency of the ledger API from 420 ms to 180 ms by adding "
                "PostgreSQL indexes"
            ),
        },
        {
            "short": "e3",
            "id": E["e3"],
            "entry_id": X["x1"],
            "source_ref": "Experience › Acme Payments",
            "text": "Wrote pytest suites that raised test coverage from 55% to 85%",
        },
        {
            "short": "e4",
            "id": E["e4"],
            "entry_id": X["x2"],
            "source_ref": "Projects › Ledger CLI",
            "text": "Built a command-line ledger in Python with SQLite storage",
        },
        {
            "short": "e5",
            "id": E["e5"],
            "entry_id": X["x2"],
            "source_ref": "Projects › Ledger CLI",
            "text": "Published the tool at [URL_1]; 120 stars on GitHub",
        },
        {
            "short": "e6",
            "id": E["e6"],
            "entry_id": None,
            "source_ref": "Skills",
            "text": "Skills: Python, Django, PostgreSQL, FastAPI, Redis, Docker, Git",
        },
        {
            "short": "e7",
            "id": E["e7"],
            "entry_id": None,
            "source_ref": "Achievements",
            "text": "Won first place at a 24-hour campus hackathon",
        },
    ],
    "education": [
        {
            "school": "Example Institute of Technology",
            "degree": "B.Tech",
            "field": "Electronics and Communication",
            "start": "2022",
            "end": "2026",
            "score": "CGPA 8.1",
        }
    ],
    "achievements": ["Won first place at a 24-hour campus hackathon"],
    "skills": ["Python", "Django", "PostgreSQL", "FastAPI", "Redis", "Docker", "Git"],
}


def material() -> dict[str, Any]:
    return copy.deepcopy(_MATERIAL)


def header() -> Header:
    return Header(
        name="Asha Verma",
        email="asha@example.com",
        phone_enc="",
        city="Pune",
        links={"github": "https://github.com/example-asha", "linkedin": "not a url"},
        url_map={"[URL_1]": "https://github.com/example-asha/ledger"},
    )


def bullet(
    bullet_id: str,
    text: str,
    source: str,
    *,
    original: str | None = None,
    cites: tuple[str, ...] = (),
    change: str | None = None,
) -> dict[str, Any]:
    """A content bullet citing evidence `source` (and `cites`), by short id."""
    original_text = original if original is not None else _text(source)
    return {
        "id": bullet_id,
        "text": text,
        "evidence_ids": [E[source], *(E[c] for c in cites)],
        "source_id": E[source],
        "original_text": original_text,
        "change": change or ("none" if text == original_text else "edited"),
        "note": "",
    }


def _text(short: str) -> str:
    return next(e["text"] for e in _MATERIAL["evidence"] if e["short"] == short)


def content(
    experience: list[dict[str, Any]] | None = None,
    projects: list[dict[str, Any]] | None = None,
    skills: list[str] | None = None,
) -> dict[str, Any]:
    """Resume content with one experience item and one project item."""
    exp = experience if experience is not None else [bullet("b1", _text("e1"), "e1")]
    proj = projects if projects is not None else [bullet("b9", _text("e4"), "e4")]
    return {
        "sections": [
            {
                "kind": "experience",
                "items": [
                    {
                        "entry_id": X["x1"],
                        "org": "Acme Payments",
                        "title": "Backend Engineering Intern",
                        "location": "Bengaluru",
                        "start": "Jan 2025",
                        "end": "Jun 2025",
                        "bullets": exp,
                    }
                ],
            },
            {
                "kind": "projects",
                "items": [
                    {
                        "entry_id": X["x2"],
                        "name": "Ledger CLI",
                        "tech": ["Python", "SQLite"],
                        "url": "[URL_1]",
                        "bullets": proj,
                    }
                ],
            },
        ],
        "education": copy.deepcopy(_MATERIAL["education"]),
        "skills": skills if skills is not None else ["Python", "Django"],
        "achievements": list(_MATERIAL["achievements"]),
    }
