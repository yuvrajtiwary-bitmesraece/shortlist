# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The default one-line brief (spec Appendix C), from the user's own profile.

For example "Ex-SDE Intern @UKG | Open-source contributor @Apple, @NestJS":
- up to two jobs, newest first: "Title @Org", or "Ex-Title @Org" once it has ended (an
  internship that ends "Jan 2027" hasn't, until then);
- open-source work: the owners of other people's repos with a merged PR of theirs;
- with neither, the degree: "B.Tech @BIT Mesra".

Nothing is invented: every part comes from an entry or evidence item. The user can
edit it on the Settings page; clearing it there writes this default again. Until they do,
it follows the profile: a new resume, new open-source work, a job that has ended since.
"""

import re
from datetime import date
from urllib.parse import urlparse

from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry

MAX_CHARS = 200
MAX_JOBS = 2
MAX_OWNERS = 3
_SETTLED = ("Ex-", "Open-source contributor ")  # parts that no date changes
_CURRENT = re.compile(r"^\s*$|present|current|now|ongoing|till date|to date", re.I)

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# "Jun '27", "Jun 27", "06/27": the year as two digits, at the end.
_SHORT_YEAR = re.compile(
    r"(?:['\u2018\u2019`]|\b(?:" + "|".join(_MONTHS) + r")[a-z]*\.?[ ,-]*"
    r"|\b(?:0?[1-9]|1[0-2]) ?[/.-] ?)(\d\d)\s*$",
    re.I,
)


def _ended(end: str, today: date) -> bool:
    """Whether a job's end date, as the resume writes it, is past. Its last month still
    counts as working there; a year alone is past once that year begins."""
    if _CURRENT.search(end):
        return False
    year = re.search(r"\b((?:19|20)\d\d)\b", end) or _SHORT_YEAR.search(end)
    if year is None:
        return True
    rest = end[: year.start(1)] + end[year.end(1) :]
    name = re.search(r"\b(" + "|".join(_MONTHS) + r")", rest.casefold())
    number = re.search(r"\b(0?[1-9]|1[0-2])\b", rest)
    month = _MONTHS.index(name.group(1)) + 1 if name else int(number.group(1)) if number else 0
    full = int(year.group(1)) + (2000 if len(year.group(1)) == 2 else 0)
    return (full, month) < (today.year, today.month)


def _owner(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname not in {"github.com", "www.github.com"}:
        return ""
    parts = [p for p in parsed.path.split("/") if p]
    return parts[0] if len(parts) >= 4 and parts[2] == "pull" else ""


def _job_part(entry: ProfileEntry, on: date | None = None) -> str:
    title, org = " ".join(entry.title.split()), " ".join(entry.org.split())
    if not title or not org:
        return title or org
    prefix = "Ex-" if _ended(entry.end_date or "", on or timezone.localdate()) else ""
    return f"{prefix}{title} @{org}"


def _jobs(user: User) -> list[ProfileEntry]:
    found = ProfileEntry.objects.filter(
        user=user, kind=ProfileEntry.Kind.EXPERIENCE, archived_at__isnull=True
    )
    return list(found.order_by("sort_order", "created_at")[:MAX_JOBS])


def generate(user: User, profile: Profile, on: date | None = None) -> str:
    """The default brief, today or as it read `on` that day."""
    parts: list[str] = []
    for entry in _jobs(user):
        part = _job_part(entry, on)
        if part:
            parts.append(part)

    mine = (profile.github_username or "").casefold()
    owners: list[str] = []
    prs = EvidenceItem.objects.filter(
        user=user, source=EvidenceItem.Source.GITHUB_PR, archived_at__isnull=True
    ).order_by("created_at")
    for item in prs.only("url"):
        owner = _owner(item.url)
        if owner and owner.casefold() != mine and owner.casefold() not in map(str.casefold, owners):
            owners.append(owner)
    if owners:
        parts.append("Open-source contributor " + ", ".join(f"@{o}" for o in owners[:MAX_OWNERS]))

    if not parts and profile.degree and profile.college_name:
        degree, college = " ".join(profile.degree.split()), " ".join(profile.college_name.split())
        parts.append(f"{degree} @{college}")

    while len(parts) > 1 and len(" | ".join(parts)) > MAX_CHARS:
        parts.pop()
    return " | ".join(parts)[:MAX_CHARS].strip()


def is_default(user: User, profile: Profile) -> bool:
    """Whether the brief is still ours, not the user's own words: every part reads as the
    default does now, or as it did the day these jobs were saved (one that ended since
    had no "Ex-" yet)."""
    now = generate(user, profile)
    if not profile.brief_line or profile.brief_line == now:
        return bool(profile.brief_line)
    jobs = _jobs(user)
    saved = min((timezone.localdate(j.created_at) for j in jobs), default=None)
    mine, today, then = (
        text.split(" | ") for text in (profile.brief_line, now, generate(user, profile, saved))
    )
    if not len(mine) == len(today) == len(then):
        return False
    return all(m in (a, b) for m, a, b in zip(mine, today, then, strict=True))


def _job_ended_since(user: User, brief: str) -> bool:
    """Whether a job this brief may call current has ended since it was saved. One query,
    and none for a brief with nothing in it that could end."""
    current = [p for p in brief.split(" | ") if " @" in p and not p.startswith(_SETTLED)]
    today = timezone.localdate()
    return bool(current) and any(
        _ended(j.end_date or "", today)
        and not _ended(j.end_date or "", timezone.localdate(j.created_at))
        for j in _jobs(user)
    )


def ensure(user: User, profile: Profile) -> str:
    """The user's brief; an empty one is filled with the default first, and a default
    that calls a finished job current says "Ex-" from now on."""
    old = profile.brief_line
    if not old or (_job_ended_since(user, old) and is_default(user, profile)):
        brief = generate(user, profile)
        if brief and brief != old:
            profile.brief_line = brief
            Profile.objects.filter(pk=profile.pk).update(brief_line=brief)
    return profile.brief_line
