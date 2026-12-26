# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Greenhouse, Lever, Ashby, ADP, Workday and Workable links → their public JSON (spec 3.5).

The same endpoints EarlyBird reads (checked with real requests, 2026-12-06):
- Greenhouse: GET boards-api.greenhouse.io/v1/boards/{board}/jobs/{id}; 404
  {"status":404,"error":"Job not found"}. `content` is HTML, entity-escaped.
- Lever: GET api.lever.co/v0/postings/{site}/{id} (api.eu.lever.co for EU sites);
  404 {"ok":false,"error":"Document not found"}. No company name in the reply.
- Ashby: no single-job endpoint; GET api.ashbyhq.com/posting-api/job-board/{board} lists
  every job with its description, and we pick ours by id. No company name either.

- ADP Workforce Now career pages (workforcenow.adp.com/…/recruitment.html?cid=…&jobId=…)
  are drawn by JavaScript, so the page itself holds no job text. The page reads
  GET /mascsr/default/careercenter/public/events/staffing/v1/job-requisitions/{jobId}?cid=
  without signing in; a job that's gone comes back 200 with no title, an unknown cid
  404 (checked 2026-12-08). No company name. Only that host: workforcenow.cloud.adp.com
  answered 500 for the same job. ADP's terms (adp.com/legal, section 3) limit access to
  what a person could do by hand and forbid harvesting personal information; one read per
  link a user saves is within that (delta 2026-12-08).

- Workday career sites ({tenant}.wd{N}.myworkdayjobs.com/{site}/job/{location}/{posting},
  optionally after a locale like /en-US, or /{site}/details/{posting}) are drawn by
  JavaScript too. The page reads GET /wday/cxs/{tenant}/{site}/job/{posting path} without
  signing in; the posting's name alone works as the path, and an unknown one is a 404
  (checked 2026-12-09). The company is the hiring entity's legal name (e.g. "… Pvt. Ltd.
  (India)"), so it goes in the header for the parser, not into `company`. robots.txt
  disallows only /refreshFacet/; one read per saved link, as with ADP (delta 2026-12-09).

- Workable (apply.workable.com/{account}/j/{code}) is drawn by JavaScript. The page reads
  GET /api/v2/accounts/{account}/jobs/{code} without signing in; 404 when it's gone. No
  company name, only the account. robots.txt allows everything and says ai-input=yes
  (checked 2026-12-25).

- Many companies show their Greenhouse jobs on their own site, with ?gh_jid={id} in the
  link (Stripe, Airbnb, MongoDB). The board's name isn't in the link: usually it's the
  site's name, otherwise the page's code has it. An id is only found on its own board, so
  a wrong guess is a 404, never another company's job.

Greenhouse's EU boards have no public API host (boards-api.eu.greenhouse.io doesn't
resolve), so those links are read as ordinary pages.
"""

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from shortlist.common.text import printable

from . import fetch
from .text import clip, html_to_text, tidy

GONE = "That job post isn't there anymore. Paste the job text if you still have it."
UNREADABLE = "We couldn't read that job board. Paste the job text instead."

_NUMERIC = re.compile(r"^\d{1,20}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
# Ashby: as the company typed it, e.g. "The Browser Company" (checked 2026-12-19).
_ASHBY_BOARD = re.compile(r"^\w[\w .&'()+,-]{0,99}$")
_LANG = re.compile(r"^[a-z]{2}_[A-Z]{2}$")
ADP_HOST = "workforcenow.adp.com"
ADP_PAGE = "/mdf/recruitment/recruitment.html"
ADP_API = "/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"
_WORKDAY_HOST = re.compile(r"^([a-z0-9][a-z0-9-]{0,62})\.(wd\d{1,3})\.myworkdayjobs\.com$")
_WORKDAY_LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")
_WORKDAY_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~%()-]{0,199}$")
_WORKABLE_CODE = re.compile(r"^[A-Za-z0-9]{6,20}$")
_WORKABLE_KINDS = {"full": "Full-time", "part": "Part-time"}
# A Greenhouse board named in a company page's code: its embed script, or a board link.
_BOARD_IN_PAGE = re.compile(
    rb"greenhouse\.io/(?:embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s<>]{0,200}?[&;])?for="
    rb"|v1/boards/|(?=[A-Za-z0-9._-]{1,100}/jobs))([A-Za-z0-9][A-Za-z0-9._-]{0,99})"
)
GUESS_TIMEOUT_S = 4.0


@dataclass(frozen=True)
class AtsRef:
    provider: Literal["greenhouse", "lever", "ashby", "adp", "workday", "workable"]
    board: str  # ADP: the client's cid; Workday: the tenant; Workable: the account
    job_id: str  # Workday: the posting's path after /job/, e.g. "India_Gurgaon/Title_R1-1"
    region: str = ""  # "eu" for Lever's EU sites; ADP: the posting's language, e.g. en_US;
    # Workday: the data centre in the host, e.g. wd1
    site: str = ""  # Workday: the career site, e.g. External


def _workday(tenant: str, region: str, path: list[str]) -> AtsRef | None:
    """{site}/job/{…}/{posting}[/apply…] or {site}/details/{posting}, after an optional
    locale."""
    if path and _WORKDAY_LOCALE.match(path[0]):
        path = path[1:]
    if "apply" in path[3:]:
        path = path[: path.index("apply", 3)]
    if len(path) < 3 or path[1] not in ("job", "details"):
        return None
    if not all(_WORKDAY_PART.match(part) for part in path):
        return None
    posting = path[2:] if path[1] == "job" else path[-1:]
    return AtsRef("workday", tenant, "/".join(posting), region, path[0])


@dataclass(frozen=True)
class JobPost:
    title: str
    company: str
    location: str
    url: str
    text: str  # what the parser reads: a header line or two, then the description
    domain: str = ""  # the company's website, when the job data names it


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
    if host == "jobs.ashbyhq.com" and _UUID.match(second) and _ASHBY_BOARD.match(unquote(first)):
        return AtsRef("ashby", unquote(first), second.lower())
    if host == ADP_HOST and parts.path.endswith(ADP_PAGE):
        query = parse_qs(parts.query)
        cid, job = query.get("cid", [""])[0], query.get("jobId", [""])[0]
        lang = query.get("lang", [""])[0]
        if _UUID.match(cid) and _NUMERIC.match(job):
            return AtsRef("adp", cid.lower(), job, lang if _LANG.match(lang) else "en_US")
    if host == "apply.workable.com" and len(path) >= 3 and second == "j":
        if _SLUG.match(first) and _WORKABLE_CODE.match(path[2]):
            return AtsRef("workable", first, path[2].upper())
        return None
    workday = _WORKDAY_HOST.match(host)
    if workday:
        return _workday(workday.group(1), workday.group(2), path)
    return None


def on_company_site(url: str, page: bytes = b"") -> list[AtsRef]:
    """A company's own page showing a Greenhouse job: the boards to try. Without the page,
    the one named like the site; with it, those its code names."""
    parts = urlsplit(url.strip())
    job_id = parse_qs(parts.query).get("gh_jid", [""])[0]
    if not _NUMERIC.match(job_id):
        return []
    labels = (parts.hostname or "").lower().split(".")
    if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in ("co", "com"):
        labels.pop()  # example.co.in
    guess = labels[-2] if len(labels) > 1 else ""
    if page:
        named = [m.group(1).decode() for m in _BOARD_IN_PAGE.finditer(page)]
        boards = [b for b in dict.fromkeys(named) if b not in (guess, "embed")][:2]
    else:
        boards = [guess] if _SLUG.match(guess) else []
    return [AtsRef("greenhouse", board, job_id) for board in boards]


def api_url(ref: AtsRef) -> str:
    if ref.provider == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs/{ref.job_id}"
    if ref.provider == "lever":
        host = "api.eu.lever.co" if ref.region == "eu" else "api.lever.co"
        return f"https://{host}/v0/postings/{ref.board}/{ref.job_id}"
    if ref.provider == "adp":
        query = urlencode({"cid": ref.board, "lang": ref.region or "en_US"})
        return f"https://{ADP_HOST}{ADP_API}/{ref.job_id}?{query}"
    if ref.provider == "workday":
        host = f"{ref.board}.{ref.region}.myworkdayjobs.com"
        return f"https://{host}/wday/cxs/{ref.board}/{ref.site}/job/{ref.job_id}"
    if ref.provider == "workable":
        return f"https://apply.workable.com/api/v2/accounts/{ref.board}/jobs/{ref.job_id}"
    return f"https://api.ashbyhq.com/posting-api/job-board/{quote(ref.board, safe='')}"


def _text(value: Any) -> str:
    return printable(value).strip() if isinstance(value, str) else ""


def assemble(title: str, details: list[str], body: str) -> str:
    header = " · ".join(d for d in details if d)
    return clip(tidy("\n".join(p for p in (title, header, "", body) if p is not None)))


def from_greenhouse(data: dict[str, Any], url: str) -> JobPost:
    title = _text(data.get("title"))
    company = _text(data.get("company_name")).removesuffix(" Job Board")  # "Rubrik Job Board"
    location = _text((data.get("location") or {}).get("name"))
    body = html_to_text(html.unescape(_text(data.get("content"))))
    link = _text(data.get("absolute_url")) or url
    return JobPost(title, company, location, link, assemble(title, [company, location], body))


def _careers_page(board: str) -> str:
    """Lever, Ashby and Workable don't name the company. When the post doesn't either, the
    board's name is all the parser has to go by."""
    return f"Careers page: {board}" if board else ""


def from_lever(data: dict[str, Any], url: str, board: str = "") -> JobPost:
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
    details = [_careers_page(board), location, workplace.capitalize(), commitment]
    return JobPost(title, "", location, link, assemble(title, details, body))


def from_ashby(data: dict[str, Any], job_id: str, url: str, board: str = "") -> JobPost:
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
        kind = _text(job.get("employmentType"))
        details = [_careers_page(board), location, workplace, kind]
        return JobPost(title, "", location, link, assemble(title, details, body))
    raise fetch.FetchError(GONE, 404)


def from_adp(data: dict[str, Any], url: str) -> JobPost:
    title = _text(data.get("requisitionTitle"))
    if not title:  # ADP answers a job that's gone with an empty requisition
        raise fetch.FetchError(GONE, 404)
    places = [
        _text((place.get("nameCode") or {}).get("shortName"))
        for place in data.get("requisitionLocations") or []
        if isinstance(place, dict)
    ]
    location = "; ".join(p for p in places if p)
    body = html_to_text(_text(data.get("requisitionDescription")))
    return JobPost(title, "", location, url, assemble(title, [location], body))


def from_workday(data: dict[str, Any], url: str) -> JobPost:
    info = data.get("jobPostingInfo") or {}
    title = _text(info.get("title"))
    if not title:
        raise fetch.FetchError(GONE, 404)
    places = [_text(info.get("location"))]
    for place in info.get("additionalLocations") or []:
        places.append(_text(place.get("descriptor") if isinstance(place, dict) else place))
    location = "; ".join(p for p in places if p)
    hiring = _text((data.get("hiringOrganization") or {}).get("name"))
    req = _text(info.get("jobReqId"))
    details = [
        hiring,
        location,
        _text(info.get("timeType")),
        _text(info.get("remoteType")),
        f"Job ID: {req}" if req else "",
        _text(info.get("jobPostingEndDateAsText")),
    ]
    body = html_to_text(_text(info.get("jobDescription")))
    link = _text(info.get("externalUrl")) or url
    return JobPost(title, "", location, link, assemble(title, details, body))


def from_workable(data: dict[str, Any], account: str, url: str) -> JobPost:
    title = _text(data.get("title"))
    places = []
    for place in data.get("locations") or [data.get("location")]:
        if isinstance(place, dict) and not place.get("hidden"):
            names = [_text(place.get(k)) for k in ("city", "region", "country")]
            places.append(", ".join(dict.fromkeys(n for n in names if n)))
    location = "; ".join(p for p in places if p)
    kind = _text(data.get("type"))
    details = [
        _careers_page(account),
        location,
        _text(data.get("workplace")).replace("_", " ").capitalize(),
        _WORKABLE_KINDS.get(kind, kind.capitalize()),
    ]
    parts = [html_to_text(_text(data.get("description")))]
    for heading, key in (("Requirements", "requirements"), ("Benefits", "benefits")):
        section = html_to_text(_text(data.get(key)))
        if section:
            parts.append(f"{heading}\n{section}")
    return JobPost(title, "", location, url, assemble(title, details, "\n\n".join(parts)))


def read(ref: AtsRef, url: str, timeout: float = fetch.TIMEOUT_S) -> JobPost:
    try:
        got = fetch.fetch(
            api_url(ref),
            max_bytes=fetch.MAX_API_BYTES,
            accept="application/json",
            timeout=timeout,
        )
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
        return from_lever(data, url, ref.board)
    if ref.provider == "adp":
        return from_adp(data, url)
    if ref.provider == "workday":
        return from_workday(data, url)
    if ref.provider == "workable":
        return from_workable(data, ref.board, url)
    return from_ashby(data, ref.job_id, url, ref.board)
