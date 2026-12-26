# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""An ordinary career page → a job post (spec 3.5).

The main text (text.page_to_text) often starts below the heading, so on its own it can
lose the job's title and the company (checked 2026-12-25 on 25 live posts: Airbnb,
Rubrik, Databricks, Built In and others). Two things on the page give them back:

- the JobPosting data (schema.org JSON-LD) most sites publish for Google's job search:
  title, company, places, kind of job and the description. Its title and places are used
  as they are. The company can be a legal entity (Amazon's is "ADCI - Karnataka"), so it
  goes in the header for the parser, as Workday's does.
- otherwise the page's own title, e.g. "Account Executive - Careers at Airbnb".

The page's text stays the body, because the published description can leave parts out
(Amazon's has no qualifications). The published one is used when the page's text is
missing (drawn by JavaScript), much shorter, or longer than we keep. Two kinds of career
site publish nothing but still say where the job is: jobs/drawn.py.
"""

import html
import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

from shortlist.common.text import printable

from . import ats, drawn, fetch
from .models import DESCRIPTION_MAX
from .text import MIN_JOB_CHARS, html_to_text, page_to_text

# What a page says about a job that was taken down, often with a 200.
_GONE = re.compile(
    r"\b404\b|\bnot found\b|\bno longer (?:available|accepting|active|open)\b"
    r"|\bnot available any ?more\b|\bbeen (?:filled|closed|removed)\b|\bcouldn.t find\b",
    re.I,
)
# Some boards send the link of a job that's gone to a search page instead.
_LIST = re.compile(r"\bjobs (?:in|near)\b|^\W*[\d,]+\+? .{0,60}\bjobs\b", re.I)
A_LIST = (
    "That link opens a list of jobs, not one job. Open the job and copy its link, or paste "
    "its text."
)
_NOWHERE = {"", "unavailable", "n/a", "null", "none"}  # Accenture's region: "unavailable"
MAX_NAME = 200
MAX_PLACES = 10
_EXTRAS = (
    ("Responsibilities", "responsibilities"),
    ("Qualifications", "qualifications"),
    ("Skills", "skills"),
    ("Education", "educationRequirements"),
    ("Experience", "experienceRequirements"),
)


def _line(value: Any) -> str:
    """One line of plain text from a string (entities decoded), else ""."""
    if not isinstance(value, str):
        return ""
    return " ".join(printable(html.unescape(value)).split())[:MAX_NAME]


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _name(value: Any) -> str:
    return _line(value.get("name") if isinstance(value, dict) else value)


def _tree(body: bytes, encoding: str | None) -> Any:
    from lxml import etree
    from lxml import html as lxml_html  # installed with trafilatura

    try:
        parser = lxml_html.HTMLParser(encoding=encoding)
    except LookupError:  # a charset nobody knows: the page's own <meta> decides
        parser = lxml_html.HTMLParser()
    try:
        return lxml_html.document_fromstring(body, parser=parser)
    except (etree.ParserError, ValueError):  # an empty page
        return None


def _published(tree: Any) -> Iterator[dict[str, Any]]:
    for script in tree.iter("script"):
        if "ld+json" not in (script.get("type") or "").lower():
            continue
        try:
            data = json.loads(script.text or "", strict=False)
        except (ValueError, RecursionError):
            continue
        for item in _list(data):
            graph = item.get("@graph") if isinstance(item, dict) else None
            for thing in _list(graph) or [item]:
                if isinstance(thing, dict) and "JobPosting" in _list(thing.get("@type")):
                    yield thing


def posting(tree: Any) -> dict[str, Any] | None:
    """The page's JobPosting; None if it has none, or lists several jobs."""
    found = {_line(job.get("title")): job for job in _published(tree)}
    found.pop("", None)
    return next(iter(found.values())) if len(found) == 1 else None


def _place(place: Any) -> str:
    address = place.get("address") if isinstance(place, dict) else place
    if not isinstance(address, dict):
        return _line(address)
    parts = [_name(address.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
    return ", ".join(dict.fromkeys(p for p in parts if p.lower() not in _NOWHERE))


def _places(job: dict[str, Any]) -> str:
    places = dict.fromkeys(p for p in map(_place, _list(job.get("jobLocation"))) if p)
    return "; ".join(list(places)[:MAX_PLACES])


def _remote(job: dict[str, Any]) -> str:
    if _line(job.get("jobLocationType")).upper() != "TELECOMMUTE":
        return ""
    where = [_name(place) for place in _list(job.get("applicantLocationRequirements"))]
    return f"Remote ({', '.join(w for w in where if w)})" if any(where) else "Remote"


def _kind(job: dict[str, Any]) -> str:
    kinds = [_line(k).replace("_", " ").capitalize() for k in _list(job.get("employmentType"))]
    return ", ".join(k for k in kinds if k)


def _rich(value: Any) -> str:
    """A description → text. Some sites escape its HTML once more."""
    if isinstance(value, dict):  # experienceRequirements: {"monthsOfExperience": 24}
        months = value.get("monthsOfExperience")
        value = f"{months} months" if months else value.get("description")
    if isinstance(value, list):
        value = "\n".join(v for v in value if isinstance(v, str))
    if not isinstance(value, str):
        return ""
    if "<" not in value and "&lt;" in value:
        value = html.unescape(value)
    return html_to_text(value)


def description(job: dict[str, Any]) -> str:
    text = _rich(job.get("description"))
    for heading, key in _EXTRAS:
        more = _rich(job.get(key))
        if more and more not in text:
            text += f"\n\n{heading}\n{more}"
    return text


def company_domain(job: dict[str, Any], url: str) -> str:
    """The company's website, as the published job names it: the email look-up then needs
    no search for it. A job board can name its own page instead (Built In does), and a
    list is usually the company's social accounts, so those must be named like it."""
    from shortlist.emails import finder  # it imports this package

    company = job.get("hiringOrganization")
    if not isinstance(company, dict):
        return ""
    here = finder.registrable(urlsplit(url).hostname)
    for key in ("sameAs", "url"):
        links = _list(company.get(key))
        for link in links:
            try:
                domain = finder.registrable(urlsplit(_line(link)).hostname)
            except ValueError:
                continue
            if not domain or finder.not_a_company_site(domain):
                continue
            theirs = domain != here and len(links) == 1
            if theirs or finder.names_company(domain, _name(company)):
                return domain
    return ""


def _flat(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().casefold()


def _social(tree: Any, key: str) -> str:
    found = tree.xpath("//meta[@property=$key]/@content", key=f"og:{key}")
    return _line(str(found[0])) if found else ""


def _title(tree: Any) -> str:
    """Of a page's two titles, the longer is the one that also names the company."""
    return max(_line(tree.findtext("head/title")), _social(tree, "title"), key=len)


def _heading(tree: Any) -> str:
    h1 = next(tree.iter("h1"), None)
    return _line(h1.text_content()) if h1 is not None else ""


def _page_name(tree: Any, text: str) -> str:
    """What the page calls itself, and its heading when neither that nor the text has it."""
    name, heading = _title(tree), _heading(tree)
    if heading and _flat(heading) not in _flat(f"{name} {text[:1000]}"):
        name = f"{heading} · {name}" if name else heading
    return "" if _flat(text).startswith(_flat(name)) else name


def read(body: bytes, url: str, encoding: str | None = None) -> ats.JobPost | None:
    """The job on a career page, or None when there's no job text on it."""
    tree = _tree(body, encoding)
    if tree is None:
        return None
    job = posting(tree)
    found = drawn.find(tree, body, url) if job is None else None
    job, text = job or found, "" if found else page_to_text(body, url)
    if job is None:
        if _GONE.search(_title(tree)) or (len(text) < MIN_JOB_CHARS and _GONE.search(text)):
            raise fetch.FetchError(ats.GONE, 404)
        if len(text) < MIN_JOB_CHARS:
            return None
        if _LIST.search(_title(tree)) and _LIST.search(_heading(tree)):
            raise fetch.FetchError(A_LIST)
        return ats.JobPost("", "", "", url, ats.assemble(_page_name(tree, text), [], text))
    published = description(job)
    if len(published) >= MIN_JOB_CHARS and (
        len(text) < len(published) * 0.6 or len(text) > DESCRIPTION_MAX
    ):
        text = published
    if len(text) < MIN_JOB_CHARS:
        return None
    title, places = _line(job.get("title")), _places(job)
    company = _name(job.get("hiringOrganization")) or _social(tree, "site_name") or _title(tree)
    header = [company, places, _remote(job), _kind(job)]
    text = ats.assemble(title, header, text)
    return ats.JobPost(title, "", places, url, text, company_domain(job, url))
