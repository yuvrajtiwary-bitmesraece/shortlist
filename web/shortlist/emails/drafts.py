# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The cold email to each address on the Email HR card (spec 3.10): the company's hiring
inboxes ("Hi there").

Written by the AI service from the user's cold email template with the person's first
name, like the referrers' messages (referrers/notes.py writes those, emails included).
Only an id and a first name go per person: never the address.
"""

from uuid import UUID

from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.outreach import personal
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers.ranking import first_name
from shortlist.runs import ai_client

from .models import EmailContact

BATCH = 10  # the AI endpoint's limit per call
EMAIL = OutreachDraft.Kind.COLD_EMAIL


def todo(
    contacts: list[EmailContact], emails: dict[UUID, OutreachDraft], current: str
) -> list[EmailContact]:
    """The addresses whose email is missing or out of date. One already sent stays as it
    was: its follow-up quotes it."""
    return [
        c
        for c in contacts
        if not (c.sent_at and c.id in emails)
        and not personal.email_is_current(emails.get(c.id), current)
    ]


def write(user: User, job: Job, contacts: list[EmailContact], current: str) -> bool:
    """Ask for these people's emails and store them. False if any failed."""
    ok = True
    for start in range(0, len(contacts), BATCH):
        batch = contacts[start : start + BATCH]
        people = [
            {"id": str(c.id), "first_name": first_name(c.full_name), "kinds": [EMAIL]}
            for c in batch
        ]
        try:
            data = ai_client.person_notes(user.pk, job.pk, people)
        except ai_client.AIServiceError:
            ok = False
            continue
        by_id = {str(n.get("id")): n for n in data.get("notes") or [] if isinstance(n, dict)}
        rows = [
            personal.email_row(
                user, job, c.id, by_id[str(c.id)][EMAIL], current, candidate_id=c.candidate_id
            )
            for c in batch
            if isinstance(by_id.get(str(c.id), {}).get(EMAIL), dict)
        ]
        if rows:
            personal.replace_emails(user, job, rows)
        ok = ok and len(rows) == len(batch)
    return ok
