# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What each EarlyBird event does to Shortlist's tables (spec 3.14, Mapping).

- PostingDiscovered → the shared job, keyed by eb_posting_id (no owner). New text since
  last time clears the cached parse, so the next run reads it again.
- PostingClosed → the job's closed_at.
- AlertRequested → for a linked user, the job in their inbox (origin earlybird, with the
  alert id and score). An alert can arrive before its job: then it waits in
  pending_alerts and each tick tries again, for 24 hours.

Every event is applied in one transaction with its processed_events row, so an event
that arrives twice (Kafka redelivers after a crash) changes things once.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.db import connection, transaction
from django.db.models import F

from shortlist.jobs.models import DESCRIPTION_MAX, Job, UserJob

from .events import AlertRequested, Envelope, PostingClosed, PostingDiscovered
from .models import EarlyBirdLink, PendingAlert

logger = logging.getLogger(__name__)

CONSUMER = "shortlist"
PENDING_FOR = timedelta(hours=24)
PENDING_BATCH = 500


@dataclass(frozen=True)
class Applied:
    outcome: str  # job | closed | linked | pending | not_linked | duplicate
    user_job: UserJob | None = None  # a job that just reached a user's inbox
    score: int | None = None


_CLAIM = """
INSERT INTO processed_events (event_id, consumer, processed_at)
VALUES (%s, %s, %s)
ON CONFLICT (event_id, consumer) DO NOTHING
RETURNING event_id
"""


def _claim(event_id: str, now: datetime) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(_CLAIM, [event_id, CONSUMER, now])
        return cursor.fetchone() is not None


def _clip(value: str, limit: int) -> str:
    return value.strip()[:limit]


def _url(value: str) -> str:
    value = value.strip()
    return value[:2000] if value.startswith(("https://", "http://")) else ""


def _job(posting: PostingDiscovered) -> str:
    description = posting.description.strip()[:DESCRIPTION_MAX]
    digest = hashlib.sha256(description.encode()).hexdigest()
    fields: dict[str, Any] = {
        "title": _clip(posting.title, 300),
        "company": _clip(posting.company, 200),
        "location_raw": _clip(posting.location_raw, 300),
        "url": _url(posting.url),
        "description": description,
        "description_sha256": digest,
    }
    job = Job.objects.filter(eb_posting_id=posting.posting_id).first()
    if job is None:
        Job.objects.create(
            source=Job.Source.EARLYBIRD, owner=None, eb_posting_id=posting.posting_id, **fields
        )
        return "job"
    if job.description_sha256 != digest:  # the post changed: read it again next time
        fields.update(parsed=None, parsed_model="", parsed_at=None)
    Job.objects.filter(pk=job.pk).update(**fields)
    return "job"


def to_inbox(user_id: Any, job: Job, alert_id: str, score: int) -> tuple[UserJob, bool]:
    """The job in the user's inbox for this alert. A job they already have (pasted, or
    opened from the alert button first) gets the alert's id and score."""
    user_job, created = UserJob.objects.get_or_create(
        user_id=user_id,
        job=job,
        defaults={
            "origin": UserJob.Origin.EARLYBIRD,
            "eb_alert_id": alert_id,
            "eb_score": score,
        },
    )
    if not created and user_job.eb_alert_id is None:
        taken = UserJob.objects.filter(eb_alert_id=alert_id).exists()
        if not taken:
            UserJob.objects.filter(pk=user_job.pk).update(eb_alert_id=alert_id, eb_score=score)
            user_job.eb_alert_id, user_job.eb_score = alert_id, score
    return user_job, created


def _alert(alert: AlertRequested, now: datetime) -> Applied:
    link = EarlyBirdLink.objects.filter(earlybird_user_id=alert.user_id).first()
    if link is None:
        return Applied("not_linked")
    job = Job.objects.filter(eb_posting_id=alert.posting_id).first()
    if job is None:
        PendingAlert.objects.get_or_create(
            eb_alert_id=alert.alert_id,
            defaults={
                "earlybird_user_id": alert.user_id,
                "eb_posting_id": alert.posting_id,
                "score": alert.score,
                "received_at": now,
            },
        )
        return Applied("pending")
    user_job, created = to_inbox(link.user_id, job, alert.alert_id, alert.score)
    return Applied("linked", user_job if created else None, alert.score)


def apply(envelope: Envelope, now: datetime) -> Applied:
    with transaction.atomic():
        if not _claim(envelope.event_id, now):
            return Applied("duplicate")
        payload = envelope.payload
        if isinstance(payload, PostingDiscovered):
            return Applied(_job(payload))
        if isinstance(payload, PostingClosed):
            Job.objects.filter(eb_posting_id=payload.posting_id).update(closed_at=payload.closed_at)
            return Applied("closed")
        return _alert(payload, now)


def retry_pending(now: datetime) -> tuple[dict[str, int], list[Applied]]:
    """Alerts whose job has arrived since go to the inbox; ones older than 24 hours go."""
    counts = {"pending_dropped": 0, "pending_linked": 0}
    counts["pending_dropped"] = PendingAlert.objects.filter(
        received_at__lt=now - PENDING_FOR
    ).delete()[0]
    waiting = list(PendingAlert.objects.order_by("received_at")[:PENDING_BATCH])
    if not waiting:
        return counts, []
    jobs = {
        job.eb_posting_id: job
        for job in Job.objects.filter(eb_posting_id__in={a.eb_posting_id for a in waiting})
    }
    links = {
        link.earlybird_user_id: link
        for link in EarlyBirdLink.objects.filter(
            earlybird_user_id__in={a.earlybird_user_id for a in waiting}
        )
    }
    arrived: list[Applied] = []
    still: list[str] = []
    for alert in waiting:
        job, link = jobs.get(alert.eb_posting_id), links.get(alert.earlybird_user_id)
        if job is None and link is not None:
            still.append(alert.eb_alert_id)
            continue
        with transaction.atomic():
            if job is not None and link is not None:
                user_job, created = to_inbox(link.user_id, job, alert.eb_alert_id, alert.score)
                counts["pending_linked"] += 1
                arrived.append(Applied("linked", user_job if created else None, alert.score))
            alert.delete()  # linked now, or the user unlinked meanwhile
    if still:
        PendingAlert.objects.filter(eb_alert_id__in=still).update(attempts=F("attempts") + 1)
    return counts, arrived
