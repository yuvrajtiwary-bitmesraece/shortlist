# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Each person's connection note, referral request and, once "Find work emails" gave them
an address, cold email (spec 3.8, 3.9, 3.10).

The AI service writes them from the user's templates with the person's first name (the
template and shortening rules live only there), and web stores them as outreach drafts
with `candidate_id`. Only an id, a first name and which messages are wanted go per
person: never their email address.

`basis()` (outreach/personal.py) fingerprints what the messages are made from. When it
changes, the card asks for new ones, in one call for everyone on it.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import transaction

from shortlist.accounts.models import User
from shortlist.emails.models import EmailContact
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import Job
from shortlist.outreach import personal
from shortlist.outreach.models import OutreachDraft
from shortlist.runs import ai_client

from .models import ReferrerCandidate
from .ranking import first_name

basis = personal.basis
BATCH = 10  # the AI endpoint's limit per call
KINDS = (OutreachDraft.Kind.CONNECTION_NOTE, OutreachDraft.Kind.REFERRAL_REQUEST)
EMAIL = OutreachDraft.Kind.COLD_EMAIL


@dataclass(frozen=True)
class Todo:
    """Messages to (re)write for one person."""

    person: ReferrerCandidate
    kinds: tuple[str, ...]
    contact: EmailContact | None = None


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


def todo(
    candidates: list[ReferrerCandidate],
    found: dict[UUID, dict[str, OutreachDraft]],
    current: str,
    contacts: dict[UUID, EmailContact] | None = None,
    emails: dict[UUID, OutreachDraft] | None = None,
) -> list[Todo]:
    """People on the card (not those who left) whose messages are missing or out of
    date: the note and referral request, and the email if there's an address."""
    contacts, emails = contacts or {}, emails or {}
    out = []
    for c in candidates:
        if c.status == ReferrerCandidate.Status.LEFT:
            continue
        kinds: list[str] = []
        note = found.get(c.id, {}).get(OutreachDraft.Kind.CONNECTION_NOTE)
        if note is None or (note.meta or {}).get("basis") != current:
            kinds += KINDS
        contact = contacts.get(c.id)
        if contact is not None and contact.outcome == EmailContact.Outcome.BOUNCED:
            contact = None  # no email to an address that bounced
        if contact is not None and contact.sent_at and contact.id in emails:
            contact = None  # what was sent stays as it was: their follow-up quotes it
        if contact is not None and not personal.email_is_current(emails.get(contact.id), current):
            kinds.append(EMAIL)
        if kinds:
            out.append(Todo(c, tuple(kinds), contact))
    return out


def stale(
    candidates: list[ReferrerCandidate],
    found: dict[UUID, dict[str, OutreachDraft]],
    current: str,
) -> list[ReferrerCandidate]:
    """People whose note or referral request is missing or out of date."""
    return [t.person for t in todo(candidates, found, current)]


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


def write(user: User, job: Job, todos: list[Todo], current: str) -> bool:
    """Ask the AI service for these people's messages and store them. False if any
    failed; the card then offers to try again."""
    ok = True
    for start in range(0, len(todos), BATCH):
        batch = todos[start : start + BATCH]
        people = [
            {
                "id": str(t.person.id),
                "first_name": first_name(t.person.full_name),
                "kinds": list(t.kinds),
            }
            for t in batch
        ]
        try:
            data = ai_client.person_notes(user.pk, job.pk, people)
        except ai_client.AIServiceError:
            ok = False
            continue
        by_id = {str(n.get("id")): n for n in data.get("notes") or [] if isinstance(n, dict)}
        notes_done: list[Todo] = []
        note_rows: list[OutreachDraft] = []
        email_rows: list[OutreachDraft] = []
        for t in batch:
            item = by_id.get(str(t.person.id))
            if item is None:
                ok = False
                continue
            if KINDS[0] in t.kinds and item.get("connection_note"):
                notes_done.append(t)
                note_rows += _rows(user, job, t.person, item, current)
            if EMAIL in t.kinds and t.contact is not None and item.get(EMAIL):
                email_rows.append(
                    personal.email_row(
                        user, job, t.contact.id, item[EMAIL], current, candidate_id=t.person.id
                    )
                )
        with transaction.atomic():
            if not still_has(user.pk, job.pk):
                return ok
            OutreachDraft.objects.filter(
                user=user,
                job=job,
                candidate_id__in=[t.person.id for t in notes_done],
                kind__in=KINDS,
            ).delete()
            OutreachDraft.objects.bulk_create(note_rows)
            if email_rows:
                personal.replace_emails(user, job, email_rows)
    return ok
