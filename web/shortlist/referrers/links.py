"""Free LinkedIn search links (spec 3.9): no credits, always shown, opened by the user.

These are plain search URLs the user opens in their own browser. Shortlist never
fetches LinkedIn.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from .roles import RoleTarget

SEARCH_URL = "https://www.linkedin.com/search/results/people/"
_SCHOOL_PATH = re.compile(r"^/school/[A-Za-z0-9\-_%.]+/?$")
_WORK_MODES = re.compile(r"\b(remote|hybrid|on-?site|wfh|work from home|anywhere)\b", re.I)


@dataclass(frozen=True)
class Link:
    label: str
    url: str


def people_search(keywords: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'keywords': ' '.join(keywords.split())})}"


def school_people(school_linkedin_url: str, company: str) -> str:
    """The school's LinkedIn alumni page, searched for the company (from PDL's
    "linkedin.com/school/ucla"), or "" if it isn't a LinkedIn school page."""
    text = (school_linkedin_url or "").strip()
    parts = urlsplit(text if "//" in text else f"https://{text}")
    host = (parts.hostname or "").lower()
    if host not in ("linkedin.com", "www.linkedin.com") or not _SCHOOL_PATH.match(parts.path):
        return ""
    path = parts.path.rstrip("/")
    return f"https://www.linkedin.com{path}/people/?{urlencode({'keywords': company})}"


def city_of(location: str) -> str:
    """The first city in a job's location: "Bengaluru, Karnataka (Hybrid)" → "Bengaluru".
    "" for remote jobs or no location."""
    text = re.sub(r"\(.*?\)", " ", location or "")
    first = re.split(r"[,/|;]| or ", text, maxsplit=1)[0]
    first = " ".join(_WORK_MODES.sub(" ", first).split()).strip(" -")
    if first.lower() in ("", "india", "in"):
        return ""
    return first


def free_links(
    *, company: str, role: RoleTarget | None, city: str, school_linkedin_url: str
) -> list[Link]:
    if not company:
        return []
    links = []
    alumni = school_people(school_linkedin_url, company)
    if alumni:
        links.append(Link(f"Your college alumni at {company}", alumni))
    if role is not None:
        links.append(Link(f"{company} {role.people}", people_search(f"{company} {role.words}")))
    else:
        links.append(Link(f"People at {company}", people_search(company)))
    links.append(
        Link(f"{company} recruiters", people_search(f"{company} recruiter {city}".strip()))
    )
    return links
