# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Onboarding work behind the views (spec 3.4): read an upload, save the confirmed
profile as entries + evidence, import GitHub, and ask the AI service to embed.

Views stay thin; everything here is testable without HTTP.
"""

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Case, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit, request_cache
from shortlist.keys import own
from shortlist.keys.models import ApiCredential
from shortlist.outreach import brief
from shortlist.runs import ai_client

from . import contact as contact_mod
from . import github, pdf
from .contact import ContactDetails
from .models import EVIDENCE_TEXT_MAX, EvidenceItem, Profile, ProfileEntry, ResumeUpload

logger = logging.getLogger(__name__)

MAX_MASKED_CHARS = 40_000  # the AI service's limit
# Bumped when reading a resume improves, so uploading the same file again reads it again.
# 2: hidden links placed next to their words, the city, several links per project.
# 3: other sections (open source, publications, leadership, …).
# 4: a second phone number is hidden; grades next to years aren't taken for a phone.
# 5: a link goes after its own word, not after the text that follows it.
# 6: "B.Tech" in the header isn't a website.
# 7: names in any style are hidden; icons and Word's bullets don't leave odd characters.
# 8: every kind of hyphen is one; unseen characters don't hide a phone number or a name.
# 9: a name beside a sidebar, or below a summary, is hidden.
# 10: usernames and sites made of the name are links.
READER_VERSION = 10
TOO_LONG = "This resume has more text than we can read. Upload a shorter version."
UPLOAD_LIMIT = (
    "You've uploaded 10 resumes today. Add your free Gemini key to keep going, or try "
    "again tomorrow."
)


class UploadLimitReached(Exception):
    message = UPLOAD_LIMIT


@dataclass(frozen=True)
class UploadResult:
    upload: ResumeUpload
    reused: bool  # same file as before: its reading is reused, no AI call


@dataclass(frozen=True)
class GitHubImport:
    created: int
    kept: int
    archived: int


def archive_fields(now: datetime) -> dict[str, Any]:
    """What archiving evidence sets. Archived evidence is kept for the resumes and fit
    reports that cite it, but never searched again, so its embedding goes (about 3 KB a
    row, and its place in the vector index): delta 2026-12-09. A new resume archives
    first and drops the vectors after its unchanged lines have copied them."""
    return {"archived_at": now, "embedding": None, "embedding_model": ""}


def get_profile(user: User) -> Profile:
    """The user's profile, made if missing. Read once per request (common/request_cache):
    the job page's cards share one row instead of each asking."""

    def read() -> Profile:
        profile, _ = Profile.objects.get_or_create(user=user)
        return profile

    return request_cache.get_or_make(("profile", user.pk), read)


def contact_for(profile: Profile, upload: ResumeUpload | None) -> ContactDetails:
    """What we know about the user's contact details, for masking and unmasking."""
    return ContactDetails(
        name=profile.full_name,
        emails=[profile.contact_email] if profile.contact_email else [],
        phones=[profile.phone] if profile.phone_enc else [],
        urls=dict(upload.url_map) if upload else {},
    )


def owner_contact(user: User, at: datetime | None = None) -> ContactDetails:
    """The user's own hidden values, from their latest confirmed resume, to put back in
    text shown to them (evidence is stored masked; this never goes to the AI). `at`: when
    that text was written. Links are numbered per resume, so a report from before a new
    resume needs the one it was made with: [URL_2] may be another link by now."""
    # One query for both: the job page's reads are counted (test_performance.py).
    later = Case(When(confirmed_at__gt=at or timezone.now(), then=1), default=0)
    upload = (
        ResumeUpload.objects.filter(user=user, confirmed_at__isnull=False)
        .only("url_map")
        .order_by(later, "-confirmed_at")
        .first()
    )
    return contact_for(get_profile(user), upload)


def current_upload(user: User) -> ResumeUpload | None:
    """The resume the user's lines come from: the last one they saved."""
    return (
        ResumeUpload.objects.filter(user=user, confirmed_at__isnull=False)
        .order_by("-confirmed_at")
        .first()
    )


def is_current(upload: ResumeUpload) -> bool:
    """The user's lines were saved from this upload, so the confirm screen opens on what
    they saved: opened on the first reading, one more fix undid every fix before it."""
    current = current_upload(upload.user) if upload.confirmed_at else None
    return current is not None and current.pk == upload.pk


def _contact_is_saved(upload: ResumeUpload) -> bool:
    """The profile's contact details are the ones the user saved with this file: no other
    resume has been read since."""
    return is_current(upload) and not (
        ResumeUpload.objects.filter(user=upload.user, extracted_at__gt=upload.extracted_at)
        .exclude(pk=upload.pk)
        .exists()
    )


def _save_contact(profile: Profile, found: ContactDetails, github_username: str) -> None:
    """A new resume is the latest truth: overwrite what it states, keep the rest."""
    if found.name:
        profile.full_name = found.name[:200]
    if found.email:
        profile.contact_email = found.email[:254]
    if found.phone:
        profile.phone = found.phone[:30]
    links = dict(profile.links or {})
    for key in ("linkedin", "github", "portfolio"):
        if value := getattr(found, key):
            links[key] = value[:500]
    profile.links = links
    # A link in the resume can be any github.com path ("github.com/asha-verma-portfolio
    # -2024" is a 46-character "username"): only a valid username is kept.
    username = github_username or github.clean_username(found.github_username)
    if username:
        profile.github_username = username
        links["github"] = f"https://github.com/{username}"


# What reading a resume changes on the profile. The upload takes up to a minute (the AI
# reads it), and a full save would write back what the profile held when it began: a
# free run used in another tab meanwhile, or settings saved meanwhile, would be undone.
_CONTACT_FIELDS = [
    "full_name",
    "contact_email",
    "phone_enc",
    "links",
    "github_username",
    "onboarding_state",
    "updated_at",
]


def process_upload(user: User, data: bytes, github_username: str = "") -> UploadResult:
    """PDF → text → masked text → AI extraction, saved for the confirm screen.

    Raises pdf.ResumeFileError, UploadLimitReached or ai_client.AIServiceError, all
    with messages that are safe to show."""
    sha256 = hashlib.sha256(data).hexdigest()
    profile = get_profile(user)
    parsed = pdf.extract_text(data)
    if len(parsed.text) > 2 * MAX_MASKED_CHARS:  # before any work is done on it
        raise pdf.ResumeFileError(TOO_LONG)
    text = contact_mod.place_links(parsed.text, parsed.anchors)
    masked = contact_mod.split_contact(text, parsed.links, user.get_full_name(), parsed.big)

    existing = ResumeUpload.objects.filter(user=user, sha256=sha256).first()
    found = masked.contact
    if existing is not None and _contact_is_saved(existing):
        found = ContactDetails()  # the user's own corrections stand
    if (
        existing is not None
        and existing.extraction
        and existing.extraction.get("reader") == READER_VERSION
    ):
        # The AI's reading of this file stands. Contact details are taken from it again:
        # another resume may have replaced them since, and the confirm screen shows them.
        _save_contact(profile, found, github_username)
        profile.onboarding_state = Profile.Onboarding.CONFIRM
        profile.save(update_fields=_CONTACT_FIELDS)
        # The newest reading is the one setup goes back to (profiles.views.onboarding).
        ResumeUpload.objects.filter(pk=existing.pk).update(extracted_at=timezone.now())
        return UploadResult(existing, reused=True)

    if len(masked.text) > MAX_MASKED_CHARS:
        raise pdf.ResumeFileError(TOO_LONG)
    # The user's own Gemini key reads it with no daily cap (delta 2026-12-08).
    mine = own.has_own(user, ApiCredential.Provider.GEMINI)
    now = timezone.now()
    if not mine and not ratelimit.hit(user, ratelimit.RESUME_UPLOADS, now):
        raise UploadLimitReached()

    # Only the masked text leaves this service. The PDF and raw text are dropped here.
    try:
        reading = ai_client.extract_profile(masked.text, user.pk)
    except ai_client.AIServiceError:
        if not mine:  # nothing was read: Google overloaded or a timeout isn't a try
            ratelimit.refund(user, ratelimit.RESUME_UPLOADS, now)
        raise
    extraction = {**reading, "reader": READER_VERSION}
    defaults: dict[str, Any] = {"page_count": parsed.page_count, "extracted_at": timezone.now()}
    if existing is None or existing.confirmed_at is None:
        defaults["url_map"] = masked.contact.urls
    else:
        # The lines saved from this file name their links by `url_map` ("[URL_2]"), and
        # another reading may number them differently: its own map stays beside it.
        extraction["urls"] = masked.contact.urls
    defaults["extraction"] = extraction

    with transaction.atomic():
        _save_contact(profile, found, github_username)
        profile.onboarding_state = Profile.Onboarding.CONFIRM
        profile.save(update_fields=_CONTACT_FIELDS)
        upload, _ = ResumeUpload.objects.update_or_create(
            user=user, sha256=sha256, defaults=defaults
        )
    return UploadResult(upload, reused=False)


def _year(value: str | None) -> int | None:
    years = re.findall(r"\b(19[5-9]\d|20\d\d|2100)\b", value or "")
    return int(years[-1]) if years else None


_BULLET_REF = re.compile(r" › bullet (\d+)$")
_NUMBERED_REF = re.compile(r"^(?:Skills › line|Achievements ›) (\d+)$")


def saved_initial(profile: Profile, upload: ResumeUpload) -> dict[str, Any]:
    """The confirm screen's values from what the user saved from this upload."""
    contact = contact_for(profile, upload)
    bullets: dict[Any, list[tuple[int, str]]] = {}
    lines: dict[str, list[tuple[int, str]]] = {"skills": [], "achievements": []}
    saved = EvidenceItem.objects.filter(
        user=profile.user, source__in=EvidenceItem.RESUME_SOURCES, archived_at__isnull=True
    ).order_by("created_at", "id")
    for n, item in enumerate(saved.only("source", "source_ref", "text", "entry_id")):
        text = contact_mod.unmask(item.text, contact)
        if item.entry_id is not None:
            at = _BULLET_REF.search(item.source_ref)  # cut off after a very long name
            bullets.setdefault(item.entry_id, []).append((int(at[1]) if at else n, text))
        elif at := _NUMBERED_REF.match(item.source_ref):
            kind = "skills" if item.source == EvidenceItem.Source.RESUME_SKILLS else "achievements"
            lines[kind].append((int(at[1]), text))

    def in_order(found: list[tuple[int, str]]) -> str:
        return "\n".join(text for _, text in sorted(found, key=lambda f: f[0]))

    links = profile.links or {}
    out: dict[str, Any] = {
        "profile": {
            "full_name": profile.full_name,
            "contact_email": profile.contact_email,
            "phone": profile.phone,
            "city": profile.city,
            "linkedin": links.get("linkedin", ""),
            "github_username": profile.github_username,
            "portfolio": links.get("portfolio", ""),
            "grad_year": profile.grad_year,
            "years_experience": profile.years_experience,
            "skills": ", ".join(profile.skills),
            "skill_lines": in_order(lines["skills"]),
            "achievements": in_order(lines["achievements"]),
        },
        "education": [],
        "experience": [],
        "projects": [],
        "other": [],
    }
    entries = ProfileEntry.objects.filter(user=profile.user, archived_at__isnull=True)
    for entry in entries.order_by("sort_order", "created_at"):
        values = {
            "start": entry.start_date,
            "end": entry.end_date,
            "bullets": in_order(bullets.get(entry.pk, [])),
            "links": "\n".join(entry.links or ([entry.url] if entry.url else [])),
        }
        if entry.kind == ProfileEntry.Kind.EDUCATION:
            values |= {"school": entry.org, "degree": entry.title, "field": entry.field}
            values |= {"location": entry.location, "score": entry.score}
            out["education"].append(values)
        elif entry.kind == ProfileEntry.Kind.EXPERIENCE:
            values |= {"title": entry.title, "org": entry.org, "location": entry.location}
            out["experience"].append(values)
        elif entry.kind == ProfileEntry.Kind.PROJECT:
            out["projects"].append({**values, "name": entry.title, "tech": ", ".join(entry.tech)})
        else:
            values |= {"section": entry.section, "title": entry.title, "org": entry.org}
            out["other"].append(values)
    return out


def confirm_initial(profile: Profile, upload: ResumeUpload) -> dict[str, Any]:
    """The confirm screen's values from the AI's reading of this upload, with hidden values
    put back for the owner."""
    contact = contact_for(profile, upload)
    urls = (upload.extraction or {}).get("urls")
    if isinstance(urls, dict):  # this reading's own numbering of the links
        contact.urls = dict(urls)

    def show(text: str | None) -> str:
        return contact_mod.unmask(text or "", contact)

    data = (upload.extraction or {}).get("profile", {})
    flagged = set((upload.extraction or {}).get("not_verbatim", []))

    def entry_flags(bullets: list[str]) -> str:
        return "\n".join(show(b) for b in bullets if b in flagged)

    education = data.get("education") or []
    first_end = education[0].get("end") if education else None
    links = profile.links or {}
    return {
        "profile": {
            "full_name": profile.full_name,
            "contact_email": profile.contact_email or profile.user.email,
            "phone": profile.phone,
            "city": profile.city or show(data.get("city"))[:100],
            "linkedin": links.get("linkedin", ""),
            "github_username": profile.github_username,
            "portfolio": links.get("portfolio", ""),
            "grad_year": profile.grad_year or _year(first_end),
            "years_experience": profile.years_experience,
            "skills": ", ".join(data.get("skills") or profile.skills),
            "skill_lines": "\n".join(show(s) for s in data.get("skill_lines") or []),
            "achievements": "\n".join(show(a) for a in data.get("achievements") or []),
        },
        "education": [
            {
                k: show(e.get(k))
                for k in ("school", "degree", "field", "location", "start", "end", "score")
            }
            for e in education
        ],
        "experience": [
            {
                **{k: show(e.get(k)) for k in ("title", "org", "location", "start", "end")},
                "bullets": "\n".join(show(b) for b in e.get("bullets") or []),
                "flagged": entry_flags(e.get("bullets") or []),
            }
            for e in data.get("experiences") or []
        ],
        "projects": [
            {
                "name": show(p.get("name")),
                "tech": ", ".join(p.get("tech") or []),
                "start": show(p.get("start")),
                "end": show(p.get("end")),
                "links": "\n".join(_entry_links(p, contact.urls)),
                "bullets": "\n".join(show(b) for b in p.get("bullets") or []),
                "flagged": entry_flags(p.get("bullets") or []),
            }
            for p in data.get("projects") or []
        ],
        "other": [
            {
                **{k: show(o.get(k)) for k in ("title", "org", "start", "end")},
                "section": show(o.get("section"))[:80] or "Other",
                "links": "\n".join(_entry_links(o, contact.urls)),
                "bullets": "\n".join(show(b) for b in o.get("bullets") or []),
                "flagged": entry_flags(o.get("bullets") or []),
            }
            for o in data.get("other") or []
        ],
    }


def _entry_links(entry: dict[str, Any], url_map: dict[str, str]) -> list[str]:
    """An entry's links, from its [URL_n] tokens (a project's `link` before version 2)."""
    tokens = entry.get("links") or ([entry["link"]] if entry.get("link") else [])
    links: list[str] = []
    for token in tokens:
        url = url_map.get(token, "") if isinstance(token, str) else ""
        if url and url not in links:
            links.append(url)
    return links


def other_text(entry: dict[str, Any]) -> str:
    """The evidence line for an other entry with no bullets: its own line, as confirmed."""
    dates = " – ".join(d for d in (entry.get("start"), entry.get("end")) if d)
    parts = [entry["title"], entry.get("org"), dates]
    return f"{entry['section']}: " + ", ".join(p for p in parts if p)


def education_text(edu: dict[str, Any]) -> str:
    """One evidence line per education entry, built only from the confirmed fields."""
    degree = edu.get("degree") or ""
    if edu.get("field"):
        degree = f"{degree} in {edu['field']}" if degree else edu["field"]
    dates = " – ".join(d for d in (edu.get("start"), edu.get("end")) if d)
    parts = [p for p in (degree, edu["school"], dates, edu.get("score")) if p]
    return ", ".join(parts)


def _cap(text: str) -> str:
    return text[:EVIDENCE_TEXT_MAX]


@transaction.atomic
def save_confirmed(
    user: User,
    upload: ResumeUpload,
    profile_data: dict[str, Any],
    education: list[dict[str, Any]],
    experience: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    others: list[dict[str, Any]] | None = None,
) -> list[Any]:
    """Save the confirm screen: profile fields, entries, and one evidence item per bullet,
    skills line, achievement, education entry and other entry without bullets. Previous
    resume entries and evidence are archived (old resume versions still resolve their
    citations); GitHub items and notes are kept. Returns the new evidence ids."""
    now = timezone.now()
    profile = Profile.objects.select_for_update().get(user=user)
    # The brief is written once and then kept. While it's still the default, it says
    # what the new resume does: messages went out calling an old job the current one.
    follows = brief.is_default(user, profile)

    profile.full_name = profile_data["full_name"]
    profile.contact_email = profile_data["contact_email"]
    profile.phone = profile_data["phone"]
    profile.city = profile_data["city"]
    profile.github_username = profile_data["github_username"]
    profile.links = {
        "linkedin": profile_data["linkedin"],
        "github": (
            f"https://github.com/{profile_data['github_username']}"
            if profile_data["github_username"]
            else ""
        ),
        "portfolio": profile_data["portfolio"],
    }
    profile.skills = profile_data["skills"]
    profile.years_experience = profile_data["years_experience"]
    profile.grad_year = profile_data["grad_year"]
    if education:
        top = education[0]
        profile.college_name = top["school"]
        profile.degree = top.get("degree") or ""
        profile.field = top.get("field") or ""
    profile.onboarding_state = Profile.Onboarding.DONE
    profile.save()
    request_cache.forget(("profile", user.pk))  # a different instance than get_profile's

    contact = contact_for(profile, upload)

    def mask(text: str) -> str:
        return _cap(contact_mod.mask_known(text, contact))

    ProfileEntry.objects.filter(user=user, archived_at__isnull=True).update(archived_at=now)
    # Archived now, but their vectors go only after unchanged lines have copied them.
    EvidenceItem.objects.filter(
        user=user, source__in=EvidenceItem.RESUME_SOURCES, archived_at__isnull=True
    ).update(archived_at=now)

    entries: list[ProfileEntry] = []
    items: list[EvidenceItem] = []

    def evidence(
        source: str, ref: str, text: str, entry: ProfileEntry | None = None, url: str = ""
    ) -> None:
        items.append(
            EvidenceItem(
                user=user,
                entry=entry,
                source=source,
                source_ref=ref[:300],
                text=mask(text),
                url=url,
            )
        )

    for i, edu in enumerate(education):
        entry = ProfileEntry(
            user=user,
            kind=ProfileEntry.Kind.EDUCATION,
            org=edu["school"],
            title=edu.get("degree") or "",
            field=edu.get("field") or "",
            location=edu.get("location") or "",
            start_date=edu.get("start") or "",
            end_date=edu.get("end") or "",
            score=edu.get("score") or "",
            sort_order=i,
        )
        entries.append(entry)
        evidence(
            EvidenceItem.Source.RESUME_BULLET,
            f"Education › {edu['school']}",
            education_text(edu),
            entry,
        )

    for i, exp in enumerate(experience):
        entry = ProfileEntry(
            user=user,
            kind=ProfileEntry.Kind.EXPERIENCE,
            org=exp["org"],
            title=exp["title"],
            location=exp.get("location") or "",
            start_date=exp.get("start") or "",
            end_date=exp.get("end") or "",
            sort_order=i,
        )
        entries.append(entry)
        for n, bullet in enumerate(exp["bullets"], start=1):
            evidence(
                EvidenceItem.Source.RESUME_BULLET,
                f"Experience › {exp['org']} › bullet {n}",
                bullet,
                entry,
            )

    for i, project in enumerate(projects):
        entry = ProfileEntry(
            user=user,
            kind=ProfileEntry.Kind.PROJECT,
            title=project["name"],
            tech=project["tech"],
            start_date=project.get("start") or "",
            end_date=project.get("end") or "",
            url=(project.get("links") or [""])[0],
            links=project.get("links") or [],
            sort_order=i,
        )
        entries.append(entry)
        for n, bullet in enumerate(project["bullets"], start=1):
            evidence(
                EvidenceItem.Source.RESUME_BULLET,
                f"Projects › {project['name']} › bullet {n}",
                bullet,
                entry,
                url=entry.url,
            )

    for i, other in enumerate(others or []):
        entry = ProfileEntry(
            user=user,
            kind=ProfileEntry.Kind.OTHER,
            section=other["section"],
            title=other["title"],
            org=other.get("org") or "",
            start_date=other.get("start") or "",
            end_date=other.get("end") or "",
            url=(other.get("links") or [""])[0],
            links=other.get("links") or [],
            sort_order=i,
        )
        entries.append(entry)
        ref = f"{other['section']} › {other['title']}"
        for n, bullet in enumerate(other["bullets"], start=1):
            evidence(EvidenceItem.Source.RESUME_BULLET, f"{ref} › bullet {n}", bullet, entry)
        if not other["bullets"]:
            # Not tied to the entry, so a draft doesn't print the line under itself. It's
            # still evidence: the fit check finds it and a draft can cite it.
            evidence(EvidenceItem.Source.RESUME_BULLET, ref, other_text(other), url=entry.url)

    for n, line in enumerate(profile_data["skill_lines"], start=1):
        evidence(EvidenceItem.Source.RESUME_SKILLS, f"Skills › line {n}", line)
    for n, line in enumerate(profile_data["achievements"], start=1):
        evidence(EvidenceItem.Source.RESUME_BULLET, f"Achievements › {n}", line)

    ProfileEntry.objects.bulk_create(entries)
    EvidenceItem.objects.bulk_create(items)
    new_ids = [item.id for item in items]
    if follows:
        profile.brief_line = brief.generate(user, profile)
        profile.save(update_fields=["brief_line"])

    # Unchanged lines keep their vectors: copy them instead of spending embedding quota.
    previous = (
        EvidenceItem.objects.filter(user=user, text=OuterRef("text"), embedding__isnull=False)
        .exclude(id__in=new_ids)
        .order_by("-created_at")
    )
    EvidenceItem.objects.filter(id__in=new_ids).update(
        embedding=Subquery(previous.values("embedding")[:1]),
        embedding_model=Coalesce(Subquery(previous.values("embedding_model")[:1]), Value("")),
    )
    EvidenceItem.objects.filter(
        user=user, archived_at__isnull=False, embedding__isnull=False
    ).update(embedding=None, embedding_model="")

    upload.confirmed_at = now
    upload.url_map = contact.urls  # may have gained links typed on the confirm screen
    upload.save(update_fields=["confirmed_at", "url_map"])
    return new_ids


def import_github(user: User, username: str) -> GitHubImport:
    """Fetch merged PRs and repos and sync them into evidence. Unchanged items are kept
    (with their vectors); changed or vanished ones are archived."""
    items = github.fetch_items(username, settings.GITHUB_TOKEN)
    now = timezone.now()
    with transaction.atomic():
        # One import at a time: two would each add every item, and twice they'd stay.
        profile = Profile.objects.select_for_update().get(pk=get_profile(user).pk)
        follows = brief.is_default(user, profile)  # it names the projects contributed to
        active = {
            (e.source, e.url): e
            for e in EvidenceItem.objects.filter(
                user=user, source__in=EvidenceItem.GITHUB_SOURCES, archived_at__isnull=True
            )
        }
        to_create: list[EvidenceItem] = []
        to_archive: list[Any] = []
        seen: set[tuple[str, str]] = set()
        kept = 0
        for item in items:
            key = (item.source, item.url)
            if key in seen:
                continue
            seen.add(key)
            text = contact_mod.mask_private(item.text)[:EVIDENCE_TEXT_MAX]
            old = active.get(key)
            if old is not None and old.text == text:
                kept += 1
                continue
            if old is not None:
                to_archive.append(old.id)
            to_create.append(
                EvidenceItem(
                    user=user, source=item.source, source_ref=item.url, text=text, url=item.url
                )
            )
        to_archive += [e.id for key, e in active.items() if key not in seen]
        EvidenceItem.objects.filter(id__in=to_archive).update(**archive_fields(now))
        EvidenceItem.objects.bulk_create(to_create)

        profile.github_username = username
        profile.links = {**profile.links, "github": f"https://github.com/{username}"}
        if follows:
            profile.brief_line = brief.generate(user, profile)
        profile.save(update_fields=["github_username", "links", "brief_line", "updated_at"])
    request_cache.forget(("profile", user.pk))
    return GitHubImport(created=len(to_create), kept=kept, archived=len(to_archive))


def embed_pending(user: User) -> int:
    """Ask the AI service to embed this user's evidence that has no vector yet.
    Raises ai_client.AIServiceError; evidence stays searchable by full text meanwhile."""
    result = ai_client.embed_evidence(user.pk)
    return int(result.get("embedded", 0))


def pending_embeddings(user: User) -> int:
    return EvidenceItem.objects.filter(
        user=user, archived_at__isnull=True, embedding__isnull=True
    ).count()
