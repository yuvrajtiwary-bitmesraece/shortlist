# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Order and reason tags for the people found (spec 3.9), and safe display of their
records.

Every tag comes from what the person's record says, never from a guess. Records are
outside input: names and titles are shown as text, and a LinkedIn link is kept only
if it really is a linkedin.com/in/ profile.
"""

import re
from collections.abc import Iterable
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from . import query as q
from . import roles

BUCKET_ORDER = {bucket: n for n, bucket in enumerate(q.BUCKETS)}

# The card's headings, in order (delta 2026-12-08).
ALUMNI_GROUP, SAME_ROLE_GROUP, HR_GROUP, LEADERS_GROUP, OTHERS_GROUP = range(5)
HR_ROLES = frozenset({roles.HR_ROLE, *roles.SUB_ROLES[roles.HR_ROLE]})
LEADER_LEVELS = frozenset({"cxo", "owner", "partner", "vp", "director", "manager"})

# Upper-cased in job titles that come all in lower case.
ACRONYMS = frozenset(
    {"ai", "api", "cto", "ceo", "cfo", "coo", "hr", "hrbp", "ii", "iii", "iv", "it", "ml",
     "qa", "sde", "sdet", "sre", "ui", "ux", "vp"}
)  # fmt: skip
_PROFILE = re.compile(r"^/in/[A-Za-z0-9\-_%.]+/?$")


def words_title(text: str) -> str:
    """Title case for lower-case text: "senior sde ii" becomes "Senior SDE II".
    Text that already has capitals is kept as it is."""
    text = " ".join(str(text or "").split())
    if text != text.lower():
        return text
    return " ".join(w.upper() if w in ACRONYMS else w[:1].upper() + w[1:] for w in text.split())


TITLES = frozenset({"dr", "mr", "mrs", "ms", "prof", "sir", "er", "adv"})


def first_name(full_name: str) -> str:
    """The first word if it's a real name (2+ letters), else "" (then notes say "Hi there").
    A title before it is left out: "Dr. Rahul Sharma" is Rahul."""
    names = (full_name or "").split()
    while len(names) > 1 and names[0].rstrip(".").lower() in TITLES:
        names.pop(0)
    word = names[0] if names else ""
    if len(word) < 2 or not all(ch.isalpha() or ch in "-'" for ch in word):
        return ""
    return word[:40]


def linkedin_profile(url: object) -> str:
    """A "linkedin.com/in/asha-verma" link → "https://www.linkedin.com/in/asha-verma",
    or "" when it isn't a LinkedIn profile URL."""
    text = str(url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text if "//" in text else f"https://{text}")
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in ("linkedin.com", "www.linkedin.com"):
        return ""
    if not _PROFILE.match(parts.path):
        return ""
    return f"https://www.linkedin.com{parts.path.rstrip('/')}"


def group_of(*, alumni: bool, bucket: str, role: str, levels: Iterable[str]) -> int:
    """Which heading someone goes under: their college first, then the job's role,
    recruiters and HR, people who lead, and everyone else."""
    if alumni:
        return ALUMNI_GROUP
    if bucket in (q.TENURE_SAME_ROLE, q.SAME_ROLE):
        return SAME_ROLE_GROUP
    if role in HR_ROLES:
        return HR_GROUP
    if set(levels) & LEADER_LEVELS:
        return LEADERS_GROUP
    return OTHERS_GROUP


def tenure_years(start: date | None, today: date) -> int:
    if start is None or start > today:
        return 0
    years = today.year - start.year
    if (today.month, today.day) < (start.month, start.day):
        years -= 1
    return years


def level_tag(levels: tuple[str, ...]) -> str:
    for level, tag in roles.LEVEL_TAGS:
        if level in levels:
            return tag
    return ""


def reasons(
    f: q.Facts, bucket: str, t: q.Target, *, company: str, college: str, city: str
) -> list[str]:
    """Like "From BIT Mesra", "4 yrs at Razorpay", "Same role", "HR · Noida", "Manager"."""
    tags = []
    if f.alumni:
        tags.append(f"From {college}" if college else "From your college")
    years = tenure_years(f.start, t.today)
    if years >= 1:
        tags.append(f"{years} yr{'s' if years != 1 else ''} at {company}")
    if f.same_role(t.role):
        tags.append("Same role")
    if f.is_hr:
        label = "Recruiter" if f.sub_role == roles.RECRUITING else "HR"
        tags.append(f"{label} · {city}" if bucket == q.HR_CITY and city else label)
    tag = level_tag(f.levels)
    if tag:
        tags.append(tag)
    return tags


def sort_key(
    bucket: str, start: date | None, sub_role: str = "", levels: tuple[str, ...] = ()
) -> tuple[Any, ...]:
    """Group order first; inside a group, longest at the company first. Within "same
    role", senior levels first; within HR, recruiters."""
    preferred = 0
    if bucket == q.SAME_ROLE and not set(levels) & set(roles.SENIOR_LEVELS):
        preferred = 1
    if bucket == q.HR_CITY and sub_role != roles.RECRUITING:
        preferred = 1
    return (
        BUCKET_ORDER.get(bucket, len(BUCKET_ORDER)),
        preferred,
        start or date.max,
    )
