"""What the job page's cards show about Hunter (spec 3.10): the key and its credits,
and each found address with its email and "Open in Gmail" link.

Shared by the referrers card (an address per person) and the Email HR card. Nothing is
sent from Shortlist: Gmail opens with the email filled in and the user presses Send.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs.models import Job
from shortlist.keys.models import ApiCredential
from shortlist.outreach import gmail
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers.ranking import first_name

from . import services
from .models import EmailContact


@dataclass(frozen=True)
class EmailBox:
    contact: EmailContact
    first_name: str
    draft: OutreachDraft | None
    gmail_url: str = ""
    gmail_cut: bool = False
    mailto_url: str = ""


def box(contact: EmailContact, draft: OutreachDraft | None) -> EmailBox:
    name = first_name(contact.full_name)
    if draft is None:
        return EmailBox(contact, name, None)
    url, cut = gmail.fit_gmail(contact.email, draft.subject, draft.body)
    return EmailBox(
        contact,
        name,
        draft,
        gmail_url=url,
        gmail_cut=cut,
        mailto_url=gmail.mailto_url(contact.email, draft.subject, draft.body),
    )


def key_url(job: Job, anchor: str) -> str:
    back = reverse("job_detail", args=[job.id]) + f"#{anchor}"
    return f"{reverse('key_page', args=['hunter'])}?{urlencode({'next': back})}"


def hunter_context(user: User, job: Job, *, anchor: str) -> dict[str, Any]:
    cred = services.credential(user)
    return {
        "has_key": services.usable(cred),
        "key_invalid": cred is not None and cred.status == ApiCredential.Status.INVALID,
        "credits_left": services.credits_left(cred, timezone.now()) if cred else None,
        "key_url": key_url(job, anchor),
        "find_cost": services.FIND_COST,
        "hr_limit": services.HR_LIMIT,
    }
