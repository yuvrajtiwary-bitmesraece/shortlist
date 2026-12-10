# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Free LinkedIn search links (spec 3.9): no credits, always shown, opened by the user.

These are plain search URLs the user opens in their own browser. Shortlist never
fetches LinkedIn. LinkedIn shows search results only to signed-in members, so the card
asks the user to sign in to LinkedIn in that browser first (delta 2026-12-09). A company
named by its website searches by its name ("Parsewave.ai" → "Parsewave"), as its people
write it.

Your network first (delta 2026-12-09): the same search, filtered by LinkedIn to your 1st-
degree connections, then to people one connection away. LinkedIn applies the filter in
the user's own signed-in browser, so Shortlist never sees who they know.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlencode

from .people import search_name
from .roles import RoleTarget

SEARCH_URL = "https://www.linkedin.com/search/results/people/"
_WORK_MODES = re.compile(r"\b(remote|hybrid|on-?site|wfh|work from home|anywhere)\b", re.I)


@dataclass(frozen=True)
class Link:
    label: str
    url: str


def people_search(keywords: str, *, network: str = "") -> str:
    """LinkedIn's people search for `keywords`; `network` "F" keeps your 1st-degree
    connections, "S" your 2nd (LinkedIn's own facet, as its filter buttons write it)."""
    query = {"keywords": " ".join(keywords.split())}
    if network:
        query |= {"network": f'["{network}"]', "origin": "FACETED_SEARCH"}
    return f"{SEARCH_URL}?{urlencode(query)}"


def network_links(*, company: str) -> list[Link]:
    """Who you already know at the company, then who your connections know there."""
    if not company:
        return []
    name = search_name(company)
    return [
        Link(f"Your connections at {company}", people_search(name, network="F")),
        Link(f"Friends of your connections at {company}", people_search(name, network="S")),
    ]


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
    name = search_name(company)
    links = []
    if college:
        alumni = people_search(f"{name} {college}")
        links.append(Link(f"People from {college} at {company}", alumni))
    if role is not None:
        links.append(Link(f"{company} {role.people}", people_search(f"{name} {role.words}")))
    else:
        links.append(Link(f"People at {company}", people_search(name)))
    links.append(Link(f"{company} recruiters", people_search(f"{name} recruiter {city}".strip())))
    return links
