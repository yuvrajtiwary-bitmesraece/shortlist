"""Each person's connection note and referral request (spec 3.8, 3.9).

The AI service writes them from the user's templates with the person's first name
(the template and shortening rules live only there), and web stores them as outreach
drafts with `candidate_id`. Only an id and a first name per person are sent.

`basis()` fingerprints what the messages are made from: the templates, brief, name,
Premium setting, the job, and the latest approved resume with its share link. When it
changes, the card asks for new notes, in one call for everyone on it.
"""

import hashlib
import json
from typing import Any
from uuid import UUID

from django.db import transaction

from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.outreach import templates
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import Profile
from shortlist.resumes.views import latest_approved
from shortlist.runs import ai_client

from .models import ReferrerCandidate
from .ranking import first_name

BASIS_VERSION = 1
BATCH = 10  # the AI endpoint's limit per call
KINDS = (OutreachDraft.Kind.CONNECTION_NOTE, OutreachDraft.Kind.REFERRAL_REQUEST)


def basis(user: User, job: Job, profile: Profile) -> str:
    version = latest_approved(user, job.id)
    chosen = templates.effective(profile.templates)
    parsed = job.parsed or {}
    data: dict[str, Any] = {
        "v": BASIS_VERSION,
        "templates": [chosen["connection_note"], chosen["referral_request"]],
        "me": [profile.full_name, profile.brief_line, profile.linkedin_premium],
        "job": [job.title, job.company, job.location_raw, job.url]
        + [parsed.get(k) for k in ("title", "company", "location", "job_id")],
        "resume": [str(version.id), version.share_enabled, version.share_token]
        if version
        else None,
    }
    blob = json.dumps(data, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def drafts_for(user: User, job: Job, ids: list[UUID]) -> dict[UUID, dict[str, OutreachDraft]]:
    found: dict[UUID, dict[str, OutreachDraft]] = {}
    if not ids:
        return found
    rows = OutreachDraft.objects.filter(
        user=user, job=job, candidate_id__in=ids, kind__in=KINDS
    ).order_by("created_at")
    for draft in rows:
        if draft.candidate_id is not None:
            found.setdefault(draft.candidate_id, {})[draft.kind] = draft
    return found


def stale(
    candidates: list[ReferrerCandidate],
    found: dict[UUID, dict[str, OutreachDraft]],
    current: str,
) -> list[ReferrerCandidate]:
    """People on the card (not those who left) whose notes are missing or out of date."""
    out = []
    for c in candidates:
        if c.status == ReferrerCandidate.Status.LEFT:
            continue
        note = found.get(c.id, {}).get(OutreachDraft.Kind.CONNECTION_NOTE)
        if note is None or (note.meta or {}).get("basis") != current:
            out.append(c)
    return out


def _rows(
    user: User, job: Job, c: ReferrerCandidate, item: dict[str, Any], current: str
) -> list[OutreachDraft]:
    note = item.get("connection_note") or {}
    referral = item.get("referral_request") or {}
    note_body, referral_body = str(note.get("body") or ""), str(referral.get("body") or "")
    common = {"user": user, "job": job, "candidate_id": c.id}
    return [
        OutreachDraft(
            **common,
            kind=OutreachDraft.Kind.CONNECTION_NOTE,
            body=note_body,
            char_count=len(note_body),
            meta={
                "char_limit": int(note.get("char_limit") or 200),
                "premium": bool(note.get("premium")),
                "shortened": [str(s) for s in note.get("shortened") or []][:6],
                "basis": current,
            },
        ),
        OutreachDraft(
            **common,
            kind=OutreachDraft.Kind.REFERRAL_REQUEST,
            body=referral_body,
            char_count=len(referral_body),
            meta={"basis": current},
        ),
    ]


def write(user: User, job: Job, candidates: list[ReferrerCandidate], current: str) -> bool:
    """Ask the AI service for these people's notes and store them. False if it failed;
    the card then offers to try again."""
    ok = True
    for start in range(0, len(candidates), BATCH):
        batch = candidates[start : start + BATCH]
        people = [{"id": str(c.id), "first_name": first_name(c.full_name)} for c in batch]
        try:
            data = ai_client.person_notes(user.pk, job.pk, people)
        except ai_client.AIServiceError:
            ok = False
            continue
        by_id = {str(n.get("id")): n for n in data.get("notes") or [] if isinstance(n, dict)}
        written = [c for c in batch if str(c.id) in by_id]
        rows = [row for c in written for row in _rows(user, job, c, by_id[str(c.id)], current)]
        with transaction.atomic():
            OutreachDraft.objects.filter(
                user=user, job=job, candidate_id__in=[c.id for c in written], kind__in=KINDS
            ).delete()
            OutreachDraft.objects.bulk_create(rows)
        ok = ok and len(written) == len(batch)
    return ok
