"""Free LinkedIn search links (spec 3.9): no credits, always shown, opened by the user.

These are plain search URLs the user opens in their own browser. Shortlist never
fetches LinkedIn.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlencode

from .roles import RoleTarget

SEARCH_URL = "https://www.linkedin.com/search/results/people/"
_WORK_MODES = re.compile(r"\b(remote|hybrid|on-?site|wfh|work from home|anywhere)\b", re.I)


@dataclass(frozen=True)
class Link:
    label: str
    url: str


def people_search(keywords: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'keywords': ' '.join(keywords.split())})}"


def city_of(location: str) -> str:
    """The first city in a job's location: "Bengaluru, Karnataka (Hybrid)" → "Bengaluru".
    "" for remote jobs or no location."""
    text = re.sub(r"\(.*?\)", " ", location or "")
    first = re.split(r"[,/|;]| or ", text, maxsplit=1)[0]
    first = " ".join(_WORK_MODES.sub(" ", first).split()).strip(" -")
    if first.lower() in ("", "india", "in"):
        return ""
    return first


def free_links(*, company: str, role: RoleTarget | None, city: str, college: str) -> list[Link]:
    if not company:
        return []
    links = []
    if college:
        alumni = people_search(f"{company} {college}")
        links.append(Link(f"People from {college} at {company}", alumni))
    if role is not None:
        links.append(Link(f"{company} {role.people}", people_search(f"{company} {role.words}")))
    else:
        links.append(Link(f"People at {company}", people_search(company)))
    links.append(
        Link(f"{company} recruiters", people_search(f"{company} recruiter {city}".strip()))
    )
    return links
