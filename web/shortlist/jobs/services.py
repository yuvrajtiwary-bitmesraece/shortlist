# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Adding a job and reading its parsed details (spec 3.5).

Saving a job never waits on the AI: the job page loads the parsed details afterwards.
The AI service parses (once per job, cached on the row) and returns this user's
deal-breakers with it; those rules live only in the AI service.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from django.db import transaction

from shortlist.common import outside, ratelimit
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.profiles.services import get_profile
from shortlist.runs import ai_client
from shortlist.runs.models import FitReport

from . import ats, fetch, page
from .models import Job, UserJob
from .text import MIN_JOB_CHARS, NO_JOB_TEXT, clip, tidy

# Sites whose terms don't allow reading their posts automatically (spec 1.2, 3.5).
PASTE_ONLY_SITES = {"linkedin.com": "LinkedIn", "lnkd.in": "LinkedIn", "naukri.com": "Naukri"}
PASTE_ONLY = "{site} doesn't let other sites read its job posts. Open the post, copy the job text and paste it here."  # noqa: E501
TOO_MANY_ADDS = "That's a lot of jobs in a minute. Wait a moment and try again."
TOO_MANY_LINKS = (
    "You've added 100 jobs by link today. Paste the job's text instead, or add the link tomorrow."
)
TOO_MANY_PARSES = (
    "You've read today's 10 free new jobs. Add your free Gemini key to keep going, or try "
    "again tomorrow."
)
_PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


class JobInputError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class JobDetails:
    parsed: dict[str, Any]
    knockouts: list[dict[str, Any]]


def paste_only_site(url: str) -> str | None:
    host = (fetch.check_url(url).hostname or "").lower()
    for domain, name in PASTE_ONLY_SITES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def _refuse_paste_only(url: str) -> None:
    site = paste_only_site(url)
    if site:
        raise fetch.FetchError(PASTE_ONLY.format(site=site))


def _from_board(url: str, body: bytes = b"") -> ats.JobPost | None:
    """A Greenhouse job shown on the company's own site, read from its board."""
    for ref in ats.on_company_site(url, body):
        try:
            return ats.read(ref, url, timeout=ats.GUESS_TIMEOUT_S)
        except fetch.FetchError:
            continue
    return None


def read_url(url: str) -> ats.JobPost:
    """A job link → its text. ATS links use their JSON APIs; anything else is fetched
    through the SSRF-safe client and reduced to its main text. A short link is judged by
    where it leads: to a job board, or to a site we don't read. An http:// link is read
    over https://, which nearly every site answers."""
    if url[:7].lower() == "http://":
        url = "https://" + url[7:]
    _refuse_paste_only(url)
    ref = ats.parse_ats_url(url)
    if ref is not None:
        return ats.read(ref, url)
    post = _from_board(url)
    if post is not None:
        return post
    try:
        got = fetch.fetch(url, check=_refuse_paste_only)
    except fetch.FetchError as exc:
        if exc.status in (404, 410):
            raise fetch.FetchError(ats.GONE, exc.status) from exc
        raise
    ref = ats.parse_ats_url(got.url)
    if ref is not None:
        return ats.read(ref, got.url)
    if not got.content_type.startswith(_PAGE_TYPES):
        raise fetch.FetchError(NO_JOB_TEXT)
    if not got.content_type.startswith("text/plain"):
        post = _from_board(got.url, got.body) or page.read(got.body, got.url, got.encoding)
        if post is None:
            raise fetch.FetchError(NO_JOB_TEXT)
        return post
    try:
        body = got.body.decode(got.encoding or "utf-8", errors="replace")
    except (LookupError, UnicodeError):  # "charset=binary": no such text encoding
        body = got.body.decode("utf-8", errors="replace")
    text = tidy(body)
    if len(text) < MIN_JOB_CHARS:
        raise fetch.FetchError(NO_JOB_TEXT)
    return ats.JobPost(title="", company="", location="", url=got.url, text=clip(text))


def add_job(user: Any, *, text: str = "", url: str = "") -> UserJob:
    """Save a pasted or linked job for `user`. The same text twice is the same job, which
    keeps a link given only the second time."""
    if not ratelimit.hit(user, ratelimit.JOB_ADDS):
        raise JobInputError(TOO_MANY_ADDS)
    if text:
        post = ats.JobPost(title="", company="", location="", url=url, text=clip(tidy(text)))
        source = Job.Source.PASTE
    else:
        if not ratelimit.hit(user, ratelimit.JOB_LINKS):
            raise JobInputError(TOO_MANY_LINKS)
        try:
            post = read_url(url)
        except fetch.FetchError as exc:
            raise JobInputError(exc.message) from exc
        source = Job.Source.URL
    digest = hashlib.sha256(post.text.encode()).hexdigest()
    with transaction.atomic():
        job, created = Job.objects.get_or_create(
            owner=user,
            description_sha256=digest,
            defaults={
                "source": source,
                "title": post.title[:300],  # empty: the parser fills it in
                "company": post.company[:200],
                "company_domain": post.domain[:200],
                "location_raw": post.location[:300],
                "url": post.url[:2000],
                "description": post.text,
            },
        )
        if not created and post.url and not job.url:
            job.url = post.url[:2000]
            job.save(update_fields=["url"])
        user_job, _ = UserJob.objects.get_or_create(
            user=user, job=job, defaults={"origin": UserJob.Origin.PASTE}
        )
    return user_job


NOT_READ_IN_DEMO = "The demo doesn't read new jobs. Sign in with Google to check your own."


def _stored_details(user: Any, job: Job) -> JobDetails:
    """No outside calls (the demo): what's already stored, with the deal-breakers from
    this user's latest fit report for the job."""
    if job.parsed is None:
        raise JobInputError(NOT_READ_IN_DEMO)
    report = (
        FitReport.objects.filter(run__user=user, run__job=job).order_by("-run__created_at").first()
    )
    return JobDetails(parsed=job.parsed, knockouts=report.knockouts if report else [])


def load_details(user: Any, user_job: UserJob) -> JobDetails:
    """Parsed job + this user's deal-breakers. A new parse counts against 10 a day, unless
    the user's own Gemini key pays for it (delta 2026-12-08); one that fails is given
    back, so "Try again" during an outage doesn't use up the day."""
    job = user_job.job
    if outside.blocked():
        return _stored_details(user, job)
    profile_at = get_profile(user).updated_at
    if job.parsed is not None:
        report = (
            FitReport.objects.filter(run__user=user, run__job=job)
            .select_related("run")
            .order_by("-run__created_at")
            .first()
        )
        if report is not None and report.run.created_at >= profile_at:
            # Parsed, and the fit report's deal-breakers came from the profile as it is
            # now: the AI service would only work out the same list again.
            return JobDetails(parsed=job.parsed, knockouts=report.knockouts)
        if user_job.knockouts is not None and user_job.knockouts_for == profile_at:
            # The same, from the last time this page asked.
            return JobDetails(parsed=job.parsed, knockouts=user_job.knockouts)
    counted = job.parsed is None and not own.has_own(user, ApiCredential.Provider.GEMINI)
    now = datetime.now(UTC)
    if counted and not ratelimit.hit(user, ratelimit.JOB_PARSES, now):
        raise JobInputError(TOO_MANY_PARSES)
    try:
        data = ai_client.parse_job(job.pk, user.pk)
    except ai_client.AIServiceError as exc:
        if counted:
            ratelimit.refund(user, ratelimit.JOB_PARSES, now)
        raise JobInputError(exc.message) from exc
    knockouts = data.get("knockouts") or []
    UserJob.objects.filter(pk=user_job.pk).update(knockouts=knockouts, knockouts_for=profile_at)
    return JobDetails(parsed=data.get("parsed") or {}, knockouts=knockouts)
