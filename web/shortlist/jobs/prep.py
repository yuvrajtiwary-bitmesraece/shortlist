# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The "Practice for this interview ↗" link to AI Mock Interview (spec 3.15).

Built from `PREP_LINK_TEMPLATE`, the same template EarlyBird's alerts use (its
`PrepLink`): `{title}`, `{company}` and `{skills}` are replaced URL-encoded, with the
skills comma-separated. Shortlist adds what this user's fit check found missing as
`gaps`, and `source=shortlist`. An empty template hides the button.

Skills are the job's own, from its parsed requirements (must-haves first). Gaps are the
skills of requirements the fit check marked missing, then partial, must-haves first,
leaving out any skill a proven requirement already shows. AI Mock Interview treats every
value as untrusted and limits it again (Appendix B).
"""

import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote_plus, urlencode

from django.conf import settings

from shortlist.runs.models import FitReport

from .models import Job

MAX_SKILLS = 8
MAX_GAPS = 5
MAX_ITEM = 40  # one skill or gap
MAX_TEXT = 120  # the title or company: AI Mock Interview's own field limit
GAP_ORDER = (("must", "missing"), ("nice", "missing"), ("must", "partial"), ("nice", "partial"))
_SOURCE = re.compile(r"[?&]source=")


def _clean(value: Any, limit: int) -> str:
    """One line of text, at most `limit` characters."""
    return " ".join(str(value or "").split())[:limit].strip()


def _unique(values: Iterable[Any], limit: int) -> list[str]:
    """Up to `limit` distinct items (case ignored). Commas separate items in the link, so
    one inside an item becomes a space."""
    seen: set[str] = set()
    found: list[str] = []
    for value in values:
        item = _clean(str(value or "").replace(",", " "), MAX_ITEM)
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            found.append(item)
            if len(found) == limit:
                break
    return found


def _requirements(job: Job) -> list[tuple[str, str, str, list[str]]]:
    """(id, kind, text, skills) for each requirement, numbered as the AI service's fit
    check numbers them: r1, r2, … over the must-haves, then the nice-to-haves."""
    parsed = job.parsed if isinstance(job.parsed, dict) else {}
    rows: list[tuple[str, str, str, list[str]]] = []
    for kind, key in (("must", "must_have"), ("nice", "nice_to_have")):
        for item in parsed.get(key) or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if text:
                skills = [str(s) for s in item.get("skills") or [] if s]
                rows.append((f"r{len(rows) + 1}", kind, text, skills))
    return rows


def skills_for(job: Job) -> list[str]:
    return _unique((s for *_, skills in _requirements(job) for s in skills), MAX_SKILLS)


def gaps_for(job: Job, report: FitReport | None) -> list[str]:
    if report is None:
        return []
    # A requirement's skills, if the job's requirements are still the ones the report
    # checked (a re-parsed job may have renumbered them).
    by_id = {rid: (text, skills) for rid, _, text, skills in _requirements(job)}
    rows = [row for row in report.requirements or [] if isinstance(row, dict)]

    def skills_of(row: dict[str, Any]) -> list[str]:
        text, skills = by_id.get(str(row.get("id")), ("", []))
        return skills if text == str(row.get("text") or "").strip() else []

    proven = {
        skill.casefold()
        for row in rows
        if row.get("status") == "proven"
        for skill in skills_of(row)
    }
    wanted = [
        skill
        for kind, status in GAP_ORDER
        for row in rows
        if row.get("kind") == kind and row.get("status") == status
        for skill in skills_of(row)
        if skill.casefold() not in proven
    ]
    return _unique(wanted, MAX_GAPS)


def latest_report(user_id: Any, job_id: Any) -> FitReport | None:
    return (
        FitReport.objects.filter(run__user_id=user_id, run__job_id=job_id)
        .order_by("-run__created_at")
        .first()
    )


def template() -> str:
    value = settings.PREP_LINK_TEMPLATE.strip()
    return value if value.startswith(("https://", "http://")) else ""


def link(job: Job, report: FitReport | None) -> str:
    """The practice link for this job, or "" when PREP_LINK_TEMPLATE is empty."""
    base = template()
    if not base:
        return ""
    skills = skills_for(job)
    gaps = gaps_for(job, report)
    url = (
        base.replace("{title}", quote_plus(_clean(job.display_title, MAX_TEXT)))
        .replace("{company}", quote_plus(_clean(job.display_company, MAX_TEXT)))
        .replace("{skills}", quote_plus(",".join(skills)))
        .replace("{gaps}", quote_plus(",".join(gaps)))
    )
    extra: list[tuple[str, str]] = []
    if gaps and "{gaps}" not in base:
        extra.append(("gaps", ",".join(gaps)))
    if not _SOURCE.search(base):
        extra.append(("source", "shortlist"))
    if extra:
        url += ("&" if "?" in url else "?") + urlencode(extra)
    return url


def context(job: Job, user_id: Any, *, interview: bool) -> dict[str, Any]:
    """The practice card's template context, as `practice`."""
    base = template()
    if not base:
        return {"practice": None}
    report = latest_report(user_id, job.pk)
    return {
        "practice": {
            "url": link(job, report),
            "gaps": gaps_for(job, report),
            "interview": interview,
        }
    }
