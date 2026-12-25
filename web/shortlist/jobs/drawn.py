# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Career sites drawn by JavaScript whose page still says where the job is.

Each gives the job in the shape of a schema.org JobPosting, which jobs/page.py reads.

- Zoho Recruit ({company}.zohorecruit.in/jobs/Careers/{id}/…) puts the job in a script on
  the page: var jobs = JSON.parse('[…]'). robots.txt allows /jobs/*.
- Oracle Recruiting (…oraclecloud.com/hcmUI/CandidateExperience/…/job/{id}, or a
  company's own domain, like careers.oracle.com) names its data service and site number on
  the page's <base>. The page reads recruitingCEJobRequisitionDetails there without
  signing in; a job that's gone is an empty list.

Both checked with real posts on 2026-12-25 (NoblQ, Gravitix; ACI Worldwide, Akamai).
"""

import json
import re
from typing import Any
from urllib.parse import urlsplit

from . import ats, fetch

_ZOHO = b"var jobs = JSON.parse('"
_JS_STRING = re.compile(rb"(?:[^'\\]|\\.)*", re.S)
_JS_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|.)", re.S)
_CONTROL = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "\n": ""}
_ORACLE_SITE = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_ORACLE_JOB = re.compile(r"/(?:job|preview)/(\d{1,20})(?:[/?#]|$)")


def _unescape(match: re.Match[str]) -> str:
    code = match.group(1)
    return chr(int(code[1:], 16)) if len(code) > 1 else _CONTROL.get(code, code)


def zoho(body: bytes, url: str) -> dict[str, Any] | None:
    start = body.find(_ZOHO)
    literal = _JS_STRING.match(body, start + len(_ZOHO)) if start >= 0 else None
    if literal is None:
        return None
    try:
        rows = json.loads(_JS_ESCAPE.sub(_unescape, literal.group().decode("utf-8", "replace")))
    except (ValueError, RecursionError):
        return None
    jobs = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if len(jobs) > 1:  # the list of every opening
        jobs = [job for job in jobs if job.get("id") and str(job["id"]) in url]
    if len(jobs) != 1:
        return None
    job = jobs[0]
    return {
        "title": job.get("Posting_Title") or job.get("Job_Opening_Name"),
        "description": job.get("Job_Description"),
        "jobLocation": {
            "address": {
                "addressLocality": job.get("City"),
                "addressRegion": job.get("State"),
                "addressCountry": job.get("Country"),
            }
        },
        "jobLocationType": "TELECOMMUTE" if job.get("Remote_Job") is True else None,
        "employmentType": job.get("Job_Type"),
        "experienceRequirements": job.get("Work_Experience"),
        "skills": job.get("Required_Skills"),
    }


def oracle_api(tree: Any, url: str) -> str:
    """Where this Oracle page reads its job from; "" for any other page."""
    base = next((b for b in tree.iter("base") if b.get("data-apibaseurl")), None)
    job = _ORACLE_JOB.search(url)
    if base is None or job is None:
        return ""
    try:
        host = (urlsplit(base.get("data-apibaseurl")).hostname or "").lower()
    except ValueError:
        return ""
    site = base.get("data-sitenumber") or ""
    if not host.endswith(".oraclecloud.com") or not _ORACLE_SITE.match(site):
        return ""
    return (
        f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
        f"?expand=all&onlyData=true&finder=ById;Id=%22{job.group(1)}%22,siteNumber={site}"
    )


def oracle(tree: Any, url: str) -> dict[str, Any] | None:
    address = oracle_api(tree, url)
    if not address:
        return None
    got = fetch.fetch(address, max_bytes=fetch.MAX_API_BYTES, accept="application/json")
    try:
        data = json.loads(got.body)
    except ValueError as exc:
        raise fetch.FetchError(ats.UNREADABLE) from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise fetch.FetchError(ats.GONE, 404)
    job = items[0]
    more = [p.get("Name") for p in job.get("secondaryLocations") or [] if isinstance(p, dict)]
    about = (job.get("ExternalDescriptionStr"), job.get("CorporateDescriptionStr"))
    return {
        "title": job.get("Title"),
        "description": "\n".join(a for a in about if isinstance(a, str) and a),
        "responsibilities": job.get("ExternalResponsibilitiesStr"),
        "qualifications": job.get("ExternalQualificationsStr"),
        "jobLocation": [job.get("PrimaryLocation"), *more],
        "employmentType": [job.get("JobSchedule"), job.get("WorkplaceType")],
    }


def find(tree: Any, body: bytes, url: str) -> dict[str, Any] | None:
    return zoho(body, url) or oracle(tree, url)
