# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Auto-prepare (spec 3.14): strong EarlyBird matches prepared in the background.

Who: linked users with their own working Gemini key who turned it on. When: an alert
with a score at or above their minimum, at most 3 a day (IST), for a job that's still
open and that they haven't run yet. Trial users are never auto-prepared: no free run is
ever spent without a click.

How: a `queued` own-key run, then one QStash message straight to the AI service
(/internal/runs/{id}/execute), so no web function waits on AI work. QStash calls back
(/internal/earlybird/prepared/{id}) when the AI service answers, and the user gets
"Ready to review". Each tick also sweeps up runs whose callback never came.
"""

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction

from shortlist.common.ids import uuid7
from shortlist.common.pacific import IST
from shortlist.jobs.models import UserJob
from shortlist.keys.models import ApiCredential
from shortlist.profiles.models import EvidenceItem, Profile
from shortlist.runs.models import Run, RunEvent
from shortlist.tasks import qstash
from shortlist.tracker import notify

from .models import AutoPrepare

logger = logging.getLogger(__name__)

DAILY_LIMIT = 3
STUCK_AFTER = timedelta(minutes=20)  # QStash never delivered, or the function died
STUCK = "Shortlist couldn't prepare this in the background. Open the job and start the check."
SWEEP_BATCH = 100


def _day_start(now: datetime) -> datetime:
    local = now.astimezone(IST)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def _ready() -> bool:
    return bool(settings.QSTASH_TOKEN and settings.AI_BASE_URL.startswith("https://"))


def consider(user_job: UserJob, score: int | None, now: datetime) -> str:
    """Start a background run for this alert if the user wants it and may. Returns
    `started`, or why not."""
    profile = Profile.objects.filter(user_id=user_job.user_id).first()
    if profile is None or not profile.auto_prepare:
        return "off"
    if score is None or score < profile.auto_prepare_min_score:
        return "below_score"
    has_key = ApiCredential.objects.filter(
        user_id=user_job.user_id, provider="gemini", status=ApiCredential.Status.OK
    ).exists()
    if not has_key:
        return "no_key"
    if user_job.job.closed_at is not None:
        return "closed"
    if Run.objects.filter(user_id=user_job.user_id, job_id=user_job.job_id).exists():
        return "has_run"
    if not EvidenceItem.objects.filter(user_id=user_job.user_id, archived_at__isnull=True).exists():
        return "no_evidence"
    today = AutoPrepare.objects.filter(user_id=user_job.user_id, created_at__gte=_day_start(now))
    if today.count() >= DAILY_LIMIT:
        return "daily_limit"
    if not _ready():
        return "no_qstash"
    run_id = uuid7()
    try:
        with transaction.atomic():
            Run.objects.create(
                id=run_id,
                user_id=user_job.user_id,
                job_id=user_job.job_id,
                kind=Run.Kind.APPLICATION,
                billing=Run.Billing.OWN_KEY,
                status=Run.Status.QUEUED,
                thread_id=str(run_id),
            )
            AutoPrepare.objects.create(run_id=run_id, user_id=user_job.user_id)
            UserJob.objects.filter(pk=user_job.pk).update(status=UserJob.Status.PREPARING)
    except IntegrityError:
        return "busy"  # another run is queued or running for this user
    if not _publish(run_id):
        Run.objects.filter(pk=run_id).update(
            status=Run.Status.FAILED, error_code="publish", error_message=STUCK, finished_at=now
        )
        UserJob.objects.filter(pk=user_job.pk).update(status=UserJob.Status.NEW)
        AutoPrepare.objects.filter(run_id=run_id).update(notified_at=now)  # nothing to say
        return "publish_failed"
    return "started"


def _publish(run_id: UUID) -> bool:
    callback = qstash.endpoint(f"/internal/earlybird/prepared/{run_id}")
    try:
        qstash.client().message.publish_json(
            url=f"{settings.AI_BASE_URL}/internal/runs/{run_id}/execute",
            body={"run_id": str(run_id)},
            retries=1,  # the AI service is idempotent; each retry is a billed message
            callback=callback,
            failure_callback=callback,
            deduplication_id=f"run-{run_id}",
        )
    except Exception as exc:
        logger.warning("auto-prepare publish failed run_id=%s error=%s", run_id, type(exc).__name__)
        return False
    qstash.count_delivery()  # the message to the AI service is a billed message too
    return True


def _interrupt_kind(run_id: Any) -> str:
    asked = (
        RunEvent.objects.filter(run_id=run_id, type=RunEvent.Type.AWAITING_INPUT)
        .order_by("-seq")
        .values_list("data", flat=True)
        .first()
    )
    return str((asked or {}).get("kind", ""))


def _message(run: Run) -> str | None:
    job = run.job
    what = job.display_title + (f" at {job.display_company}" if job.display_company else "")
    if run.status == Run.Status.AWAITING_INPUT:
        if _interrupt_kind(run.pk) == "review":
            return f"Ready to review: {what}. Your fit check and tailored resume are waiting."
        return f"{what}: one question for you before Shortlist goes on."
    if run.status == Run.Status.COMPLETED:
        return f"Fit check done: {what}."
    if run.status == Run.Status.FAILED:
        reason = run.error_message or "something went wrong."
        return f"Shortlist couldn't prepare {what}: {reason}"
    return None  # cancelled: the user stopped it themselves


def finish(run_id: Any, now: datetime) -> str:
    """Tell the user how a background run went, once. Nothing yet while it runs."""
    row = AutoPrepare.objects.select_related("run__job").filter(run_id=run_id).first()
    if row is None:
        return "unknown"
    run = row.run
    if row.notified_at is not None:
        return "already"
    if run.status in Run.ACTIVE:
        return "running"
    claimed = AutoPrepare.objects.filter(run_id=run_id, notified_at__isnull=True).update(
        notified_at=now
    )
    if not claimed:
        return "already"
    if run.status in (Run.Status.FAILED, Run.Status.CANCELLED):
        UserJob.objects.filter(
            user_id=run.user_id, job_id=run.job_id, status=UserJob.Status.PREPARING
        ).update(status=UserJob.Status.NEW)
    text = _message(run)
    if text is not None:
        notify.send(run.user_id, "prepared", text, f"/jobs/{run.job_id}")
    return "notified"


def sweep(now: datetime) -> dict[str, int]:
    """Runs QStash never delivered (or whose function died) fail with a plain message,
    so the user can start one; finished runs whose callback never came are reported."""
    stuck = list(
        AutoPrepare.objects.filter(
            notified_at__isnull=True,
            run__status__in=Run.ACTIVE,
            run__created_at__lt=now - STUCK_AFTER,
        ).values_list("run_id", flat=True)[:SWEEP_BATCH]
    )
    failed = Run.objects.filter(pk__in=stuck, status__in=Run.ACTIVE).update(
        status=Run.Status.FAILED, error_code="background", error_message=STUCK, finished_at=now
    )
    waiting = list(
        AutoPrepare.objects.filter(notified_at__isnull=True)
        .exclude(run__status__in=Run.ACTIVE)
        .values_list("run_id", flat=True)[:SWEEP_BATCH]
    )
    told = sum(1 for run_id in waiting if finish(run_id, now) == "notified")
    return {"auto_stuck": failed, "auto_notified": told}
