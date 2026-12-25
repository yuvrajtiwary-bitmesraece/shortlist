# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Reads and writes for tailored resumes (statements in sql.py).

`material()` is what drafting may use: the user's active entries with their bullets,
the rest of their evidence, skills and achievements. Evidence text is masked (contact
details are tokens), so it's safe to send to the model. `header()` is the opposite:
real contact details, for the PDF only.
"""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from .. import sql
from ..db import Database

SECTION_OF = {"experience": "experience", "project": "projects", "other": "other"}


async def material(db: Database, user_id: UUID) -> dict[str, Any]:
    """Entries (experience, projects, other sections) with short ids x1…, every evidence
    item with a short id e1… (entry bullets first, in resume order), education,
    achievements, and the skills section's lines as written."""
    async with db.connection() as conn:
        entries = await (await conn.execute(sql.RESUME_ENTRIES, {"user_id": user_id})).fetchall()
        evidence = await (await conn.execute(sql.RESUME_EVIDENCE, {"user_id": user_id})).fetchall()
        skills_row = await (await conn.execute(sql.RESUME_SKILLS, {"user_id": user_id})).fetchone()
        upload = await (await conn.execute(sql.RESUME_UPLOAD, {"user_id": user_id})).fetchone()

    by_entry: dict[UUID, list[dict[str, Any]]] = {}
    others: list[dict[str, Any]] = []
    for row in evidence:
        if row["entry_id"] is not None and row["source"] == "resume_bullet":
            by_entry.setdefault(row["entry_id"], []).append(row)
        else:
            others.append(row)

    out_entries: list[dict[str, Any]] = []
    education: list[dict[str, Any]] = []
    evidence_out: list[dict[str, Any]] = []
    for kind in ("experience", "project", "other"):
        for row in (e for e in entries if e["kind"] == kind):
            bullets = []
            for item in by_entry.get(row["id"], []):
                short = f"e{len(evidence_out) + 1}"
                evidence_out.append(_evidence(short, item, row["id"]))
                bullets.append(short)
            out_entries.append(
                {
                    "short": f"x{len(out_entries) + 1}",
                    "id": str(row["id"]),
                    "kind": SECTION_OF[kind],
                    "section": row.get("section") or "",
                    "org": row["org"],
                    "title": row["title"],
                    "location": row["location"],
                    "start": row["start_date"],
                    "end": row["end_date"],
                    "tech": list(row["tech"] or []),
                    "url": row["url"],
                    "links": list(row.get("links") or []) or ([row["url"]] if row["url"] else []),
                    "bullets": bullets,
                }
            )
    for row in (e for e in entries if e["kind"] == "education"):
        education.append(
            {
                "school": row["org"],
                "degree": row["title"],
                "field": row["field"],
                "start": row["start_date"],
                "end": row["end_date"],
                "score": row["score"],
                "location": row["location"],
            }
        )
        for item in by_entry.get(row["id"], []):  # education's own evidence line
            evidence_out.append(_evidence(f"e{len(evidence_out) + 1}", item, None))
    achievements = []
    skill_lines: list[tuple[int, str]] = []
    for item in others:
        evidence_out.append(_evidence(f"e{len(evidence_out) + 1}", item, None))
        if item["source"] == "resume_bullet" and item["source_ref"].startswith("Achievements"):
            achievements.append(item["text"])
        if item["source"] == "resume_skills":
            number = item["source_ref"].rsplit(" ", 1)[-1]
            skill_lines.append((int(number) if number.isdigit() else 0, item["text"]))
    return {
        "entries": out_entries,
        "evidence": evidence_out,
        "education": education,
        "achievements": achievements,
        "skill_lines": [text for _, text in sorted(skill_lines, key=lambda s: s[0])],
        "skills": list(skills_row["skills"] or []) if skills_row else [],
        "upload_id": str(upload["id"]) if upload else None,  # whose [URL_n] these are
    }


def _evidence(short: str, row: dict[str, Any], entry_id: UUID | None) -> dict[str, Any]:
    return {
        "short": short,
        "id": str(row["id"]),
        "entry_id": str(entry_id) if entry_id else None,
        "source_ref": row["source_ref"],
        "text": row["text"],
    }


@dataclass
class Header:
    name: str = ""
    email: str = ""
    phone_enc: str = ""
    city: str = ""
    links: dict[str, str] = field(default_factory=dict)
    url_map: dict[str, str] = field(default_factory=dict)


async def header(db: Database, user_id: UUID, upload_id: str | None = None) -> Header:
    """`upload_id`: the resume the content was drafted from (material()["upload_id"])."""
    async with db.connection() as conn:
        params = {"user_id": user_id, "upload_id": upload_id}
        row = await (await conn.execute(sql.RESUME_HEADER, params)).fetchone()
    if row is None:
        return Header()
    return Header(
        name=row["full_name"],
        email=row["contact_email"],
        phone_enc=row["phone_enc"],
        city=row["city"],
        links={k: str(v) for k, v in (row["links"] or {}).items() if v},
        url_map={k: str(v) for k, v in (row["url_map"] or {}).items() if v},
    )


async def save_draft(
    db: Database,
    *,
    version_id: UUID,
    user_id: UUID,
    job_id: UUID,
    run_id: UUID,
    content: dict[str, Any],
    verification: dict[str, Any],
    critic: dict[str, Any],
) -> UUID | None:
    """Insert or refresh the run's draft. None if it was already approved."""
    async with db.connection() as conn:
        row = await (
            await conn.execute(
                sql.UPSERT_RESUME_DRAFT,
                {
                    "id": version_id,
                    "user_id": user_id,
                    "job_id": job_id,
                    "run_id": run_id,
                    "content": Jsonb(content),
                    "verification": Jsonb(verification),
                    "critic": Jsonb(critic),
                },
            )
        ).fetchone()
    return row["id"] if row else None


async def approve(
    db: Database,
    *,
    run_id: UUID,
    content: dict[str, Any],
    pdf_path: str,
    pdf_sha256: str,
    pages: int,
    share_token: str,
) -> tuple[UUID, str] | None:
    """Mark the run's version approved. The share token is kept if it already had one
    (a retried render keeps the same link)."""
    async with db.connection() as conn:
        row = await (
            await conn.execute(
                sql.APPROVE_RESUME_VERSION,
                {
                    "run_id": run_id,
                    "content": Jsonb(content),
                    "pdf_path": pdf_path,
                    "pdf_sha256": pdf_sha256,
                    "pages": pages,
                    "share_token": share_token,
                },
            )
        ).fetchone()
    return (row["id"], row["share_token"]) if row else None


async def mark_prepared(db: Database, user_id: UUID, job_id: UUID) -> None:
    async with db.connection() as conn:
        await conn.execute(sql.MARK_JOB_PREPARED, {"user_id": user_id, "job_id": job_id})
