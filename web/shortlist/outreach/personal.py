# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Messages for named people, stored as outreach drafts (spec 3.8, 3.9, 3.10).

The AI service writes them from the user's templates with the person's first name: a
connection note and referral request for a referrer, a cold email for an address
"Find work emails" found. Web stores them here and shows them on the job's cards.

`basis()` fingerprints what they're made from: the templates, brief, name, links,
Premium setting, the job, and the latest approved resume (its share link, and the run
whose "why me" line the email reuses). When it changes, the cards ask for new ones.
A cold email is stored with `meta.email_contact_id`, the address it's written for.
"""

import hashlib
import json
from typing import Any
from uuid import UUID

from django.db import transaction

from shortlist.accounts.models import User
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import Job
from shortlist.profiles.models import Profile
from shortlist.resumes.views import latest_approved

from . import templates
from .models import OutreachDraft

BASIS_VERSION = 2  # 2: cold emails to named people (Block 7)
EMAIL_KIND = OutreachDraft.Kind.COLD_EMAIL


def basis(user: User, job: Job, profile: Profile) -> str:
    version = latest_approved(user, job.id)
    chosen = templates.effective(profile.templates)
    parsed = job.parsed or {}
    data: dict[str, Any] = {
        "v": BASIS_VERSION,
        "templates": [
            chosen[k]
            for k in (
                "connection_note",
                "referral_request",
                "cold_email_subject",
                "cold_email_body",
            )
        ],
        "me": [profile.full_name, profile.brief_line, profile.linkedin_premium, profile.links],
        "job": [job.title, job.company, job.location_raw, job.url]
        + [parsed.get(k) for k in ("title", "company", "location", "job_id")],
        "resume": [str(version.id), str(version.run_id), version.share_enabled, version.share_token]
        if version
        else None,
    }
    blob = json.dumps(data, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def email_drafts(user: User, job: Job, contact_ids: list[UUID]) -> dict[UUID, OutreachDraft]:
    """The cold email written for each of these addresses, if there is one."""
    found: dict[UUID, OutreachDraft] = {}
    if not contact_ids:
        return found
    rows = OutreachDraft.objects.filter(
        user=user,
        job=job,
        kind=EMAIL_KIND,
        run__isnull=True,
        meta__email_contact_id__in=[str(i) for i in contact_ids],
    ).order_by("created_at")
    for draft in rows:
        found[UUID(str((draft.meta or {}).get("email_contact_id")))] = draft
    return found


def email_is_current(draft: OutreachDraft | None, current: str) -> bool:
    return draft is not None and (draft.meta or {}).get("basis") == current


def email_row(
    user: User,
    job: Job,
    contact_id: UUID,
    item: dict[str, Any],
    current: str,
    *,
    candidate_id: UUID | None = None,
) -> OutreachDraft:
    body = str(item.get("body") or "")
    return OutreachDraft(
        user=user,
        job=job,
        kind=EMAIL_KIND,
        candidate_id=candidate_id,
        subject=str(item.get("subject") or "")[:300],
        body=body,
        char_count=len(body),
        meta={
            "email_contact_id": str(contact_id),
            "basis": current,
            "max_words": int(item.get("max_words") or 120),
            "word_count": int(item.get("word_count") or len(body.split())),
            "shortened": [str(s) for s in item.get("shortened") or []][:6],
            "why_me": bool(item.get("why_me")),
        },
    )


def replace_emails(user: User, job: Job, rows: list[OutreachDraft]) -> None:
    """Store new cold emails, replacing the ones written for the same addresses."""
    ids = [str((r.meta or {}).get("email_contact_id")) for r in rows]
    with transaction.atomic():
        if not still_has(user.pk, job.pk):
            return
        OutreachDraft.objects.filter(
            user=user,
            job=job,
            kind=EMAIL_KIND,
            run__isnull=True,
            meta__email_contact_id__in=ids,
        ).delete()
        OutreachDraft.objects.bulk_create(rows)
