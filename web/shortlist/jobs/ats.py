"""Greenhouse, Lever and Ashby job links → their public JSON APIs (spec 3.5).

The same endpoints EarlyBird reads (checked with real requests, 2026-12-06):
- Greenhouse: GET boards-api.greenhouse.io/v1/boards/{board}/jobs/{id}; 404
  {"status":404,"error":"Job not found"}. `content` is HTML, entity-escaped.
- Lever: GET api.lever.co/v0/postings/{site}/{id} (api.eu.lever.co for EU sites);
  404 {"ok":false,"error":"Document not found"}. No company name in the reply.
- Ashby: no single-job endpoint; GET api.ashbyhq.com/posting-api/job-board/{board} lists
  every job with its description, and we pick ours by id. No company name either.

Greenhouse's EU boards have no public API host (boards-api.eu.greenhouse.io doesn't
resolve), so those links are read as ordinary pages.
"""

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from . import fetch
from .text import clip, html_to_text, tidy

GONE = "That job post isn't there anymore. Paste the job text if you still have it."
UNREADABLE = "We couldn't read that job board. Paste the job text instead."

_NUMERIC = re.compile(r"^\d{1,20}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


@dataclass(frozen=True)
class AtsRef:
    provider: Literal["greenhouse", "lever", "ashby"]
    board: str
    job_id: str
    region: str = ""  # "eu" for Lever's EU sites


@dataclass(frozen=True)
class JobPost:
    title: str
    company: str
    location: str
    url: str
    text: str  # what the parser reads: a header line or two, then the description


def parse_ats_url(url: str) -> AtsRef | None:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    path = [s for s in parts.path.split("/") if s]
    first, second = [*path, "", ""][:2]
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if len(path) >= 3 and second == "jobs" and _SLUG.match(first) and _NUMERIC.match(path[2]):
            return AtsRef("greenhouse", first, path[2])
        query = parse_qs(parts.query)
        board, job = query.get("for", [""])[0], query.get("token", [""])[0]
        if path[:2] == ["embed", "job_app"] and _SLUG.match(board) and _NUMERIC.match(job):
            return AtsRef("greenhouse", board, job)
        return None
    known_id = _SLUG.match(first) and _UUID.match(second)
    if host in ("jobs.lever.co", "jobs.eu.lever.co") and known_id:
        region = "eu" if host == "jobs.eu.lever.co" else ""
        return AtsRef("lever", first, second.lower(), region)
    if host == "jobs.ashbyhq.com" and known_id:
        return AtsRef("ashby", first, second.lower())
    return None


def api_url(ref: AtsRef) -> str:
    if ref.provider == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs/{ref.job_id}"
    if ref.provider == "lever":
        host = "api.eu.lever.co" if ref.region == "eu" else "api.lever.co"
        return f"https://{host}/v0/postings/{ref.board}/{ref.job_id}"
    return f"https://api.ashbyhq.com/posting-api/job-board/{ref.board}"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _assemble(title: str, details: list[str], body: str) -> str:
    header = " · ".join(d for d in details if d)
    return clip(tidy("\n".join(p for p in (title, header, "", body) if p is not None)))


def from_greenhouse(data: dict[str, Any], url: str) -> JobPost:
    title = _text(data.get("title"))
    company = _text(data.get("company_name"))
    location = _text((data.get("location") or {}).get("name"))
    body = html_to_text(html.unescape(_text(data.get("content"))))
    link = _text(data.get("absolute_url")) or url
    return JobPost(title, company, location, link, _assemble(title, [company, location], body))


def from_lever(data: dict[str, Any], url: str) -> JobPost:
    title = _text(data.get("text"))
    categories = data.get("categories") or {}
    places = [p for p in categories.get("allLocations") or [] if isinstance(p, str)]
    location = "; ".join(places) or _text(categories.get("location"))
    workplace = _text(data.get("workplaceType"))
    commitment = _text(categories.get("commitment"))
    parts = [_text(data.get("descriptionPlain"))]
    for item in data.get("lists") or []:
        parts.append(_text(item.get("text")) + "\n" + html_to_text(_text(item.get("content"))))
    parts.append(_text(data.get("additionalPlain")))
    body = "\n\n".join(p for p in parts if p)
    link = _text(data.get("hostedUrl")) or url
    details = [location, workplace.capitalize(), commitment]
    return JobPost(title, "", location, link, _assemble(title, details, body))


def from_ashby(data: dict[str, Any], job_id: str, url: str) -> JobPost:
    for job in data.get("jobs") or []:
        if str(job.get("id", "")).lower() != job_id:
            continue
        title = _text(job.get("title"))
        places = [_text(job.get("location"))]
        places += [_text(s.get("location")) for s in job.get("secondaryLocations") or []]
        location = "; ".join(p for p in places if p)
        workplace = _text(job.get("workplaceType"))
        body = _text(job.get("descriptionPlain")) or html_to_text(_text(job.get("descriptionHtml")))
        link = _text(job.get("jobUrl")) or url
        details = [location, workplace, _text(job.get("employmentType"))]
        return JobPost(title, "", location, link, _assemble(title, details, body))
    raise fetch.FetchError(GONE, 404)


def read(ref: AtsRef, url: str) -> JobPost:
    try:
        got = fetch.fetch(api_url(ref), max_bytes=fetch.MAX_API_BYTES, accept="application/json")
    except fetch.FetchError as exc:
        if exc.status == 404:
            raise fetch.FetchError(GONE, 404) from exc
        raise
    try:
        data = json.loads(got.body)
    except ValueError as exc:
        raise fetch.FetchError(UNREADABLE) from exc
    if not isinstance(data, dict):
        raise fetch.FetchError(UNREADABLE)
    if ref.provider == "greenhouse":
        return from_greenhouse(data, url)
    if ref.provider == "lever":
        return from_lever(data, url)
    return from_ashby(data, ref.job_id, url)
