# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Export my data, and delete everything (spec 7).

Export: one JSON file with everything Shortlist keeps about the user, in their own
words and numbers. Not in it: embedding vectors (numbers only a model reads), the
encrypted key values (only provider, last 4 and status), and share-link tokens (a
file that gets forwarded shouldn't open the user's resume to anyone).

Delete everything, in this order:
1. the user's PDFs in Storage. If Storage refuses, nothing else is deleted, so a retry
   finds the same account and tries again (a file already gone counts as deleted);
2. in one transaction: the AI service's LangGraph checkpoints for the user's runs, their
   AI usage rows (counted under their user id) and the user, whose rows go with them
   (Django's on_delete=CASCADE on every user and job foreign key, pasted jobs included).
   One row stays, without the email: what they used of the free tier, under a keyed hash
   of their email, so signing up again doesn't start it over (accounts/free_uses.py).
The view then signs them out. The log keeps only the user id and that it happened.

Delete one job (delta 2026-12-09): the user's own work for it goes, the same way and in
the same order (its PDFs first, then its runs' checkpoints and rows in one transaction).
A pasted job is the user's own, so the job goes with all of it. An EarlyBird job is
shared, so only the user's rows for it go (the nightly clean-up removes EarlyBird jobs
nobody has). What Shortlist's Exa key spent on it stays counted: searches are kept,
without the job. A free run held by a run that was waiting for an answer goes back. A
job still being prepared isn't deleted until that's done.
"""

import logging
from collections import defaultdict
from datetime import datetime
from typing import Any

from django.db import connection, transaction
from django.db.models import F, Model, Q, QuerySet
from django.utils import timezone

from shortlist.accounts import free_uses
from shortlist.accounts.models import User
from shortlist.common import request_cache
from shortlist.emails.models import EmailContact
from shortlist.integrations.earlybird.models import EarlyBirdLink
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import UserJob
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry, ResumeUpload
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.resumes import storage
from shortlist.resumes.models import ResumeVersion
from shortlist.runs import stale
from shortlist.runs.models import LlmUsageDaily, Run
from shortlist.tasks.maintenance import CHECKPOINT_TABLES
from shortlist.tracker.models import (
    Application,
    ApplicationEvent,
    Notification,
    PushSubscription,
    Reminders,
)

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1


class JobBusy(Exception):
    """A run for the job is still going: deleting it would pull the job from under it."""

    message = (
        "Shortlist is still preparing this job, so it wasn't deleted. Delete it once that's "
        "done: it takes a minute or two."
    )


class JobDeleteFailed(Exception):
    """Storage didn't delete the job's PDFs; nothing was deleted."""

    message = (
        "We couldn't delete this job's resume PDFs just now, so nothing was deleted. "
        "Please try again in a minute."
    )


class DeleteFailed(Exception):
    """Storage didn't delete the user's files; nothing else was deleted."""

    message = (
        "We couldn't delete your PDF files just now, so nothing was deleted. "
        "Please try again in a minute."
    )


class StillWorking(DeleteFailed):
    """A run is going: what it writes next would stay behind after its owner is gone."""

    message = (
        "Shortlist is still preparing one of your jobs, so nothing was deleted. Try again "
        "once that's done: it takes a minute or two."
    )


def _is_going(runs: QuerySet[Run], now: datetime) -> bool:
    going = runs.filter(status__in=Run.ACTIVE).only("status", "started_at", "created_at")
    return any(not stale.is_stale(run, now) for run in going)


def _fields(row: Model, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    """A row's own columns (foreign keys as ids), minus `exclude`."""
    return {
        field.attname: getattr(row, field.attname)
        for field in row._meta.concrete_fields
        if field.name not in exclude and field.attname not in exclude
    }


def _rows(rows: QuerySet[Any], exclude: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [_fields(row, exclude) for row in rows]


def export_data(user: User, now: datetime) -> dict[str, Any]:
    """Everything Shortlist keeps about `user`, ready for json.dumps(cls=DjangoJSONEncoder)."""
    profile = Profile.objects.filter(user=user).first()
    profile_data = None
    if profile is not None:
        profile_data = _fields(profile, exclude=("phone_enc",))
        profile_data["phone"] = profile.phone  # theirs, decrypted for them
    user_jobs = UserJob.objects.filter(user=user).select_related("job").order_by("created_at")
    runs = Run.objects.filter(user=user).select_related("fit_report").order_by("created_at")
    applications = Application.objects.filter(user=user).order_by("created_at")
    events: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for event in ApplicationEvent.objects.filter(application__user=user).order_by("created_at"):
        events[event.application_id].append(_fields(event))
    return {
        "format": FORMAT_VERSION,
        "exported_at": now,
        "account": {"email": user.email, "date_joined": user.date_joined},
        "profile": profile_data,
        "entries": _rows(ProfileEntry.objects.filter(user=user).order_by("sort_order")),
        "evidence": _rows(
            EvidenceItem.objects.filter(user=user).order_by("created_at"),
            exclude=("embedding",),
        ),
        # Each resume's reading by the AI (masked) and the links found in it.
        "resume_uploads": _rows(
            ResumeUpload.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "jobs": [
            {
                **_fields(item, exclude=("user",)),
                "job": _fields(item.job, exclude=("parsed",)),
            }
            for item in user_jobs
        ],
        "runs": [
            {
                **_fields(run, exclude=("user",)),
                "fit_report": _fields(run.fit_report) if hasattr(run, "fit_report") else None,
            }
            for run in runs
        ],
        "resumes": _rows(
            ResumeVersion.objects.filter(user=user).order_by("created_at"),
            exclude=("user", "share_token"),
        ),
        "drafts": _rows(
            OutreachDraft.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "referrers": _rows(
            ReferrerCandidate.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "searches": _rows(
            ReferrerSearch.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "email_contacts": _rows(
            EmailContact.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "applications": [
            {
                **_fields(application, exclude=("user",)),
                "events": events[application.pk],
            }
            for application in applications
        ],
        "notifications": _rows(
            Notification.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "reminders": {
            "settings": _rows(Reminders.objects.filter(user=user), exclude=("user",)),
            # The device and dates only: the address and keys only work for Shortlist.
            "devices": [
                {
                    "device": sub.device,
                    "created_at": sub.created_at,
                    "last_sent_at": sub.last_sent_at,
                }
                for sub in PushSubscription.objects.filter(user=user).order_by("created_at")
            ],
        },
        "keys": [
            {
                "provider": key.provider,
                "last4": key.last4,
                "status": key.status,
                "created_at": key.created_at,
            }
            for key in ApiCredential.objects.filter(user=user).order_by("created_at")
        ],
        "security_events": _rows(
            SecurityEvent.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "earlybird": _earlybird(user),
    }


def _earlybird(user: User) -> dict[str, Any] | None:
    link = EarlyBirdLink.objects.filter(user=user).first()
    if link is None:
        return None
    return {"earlybird_user_id": link.earlybird_user_id, "linked_at": link.linked_at}


def _delete_checkpoints(run_ids: list[str]) -> int:
    """The AI service's LangGraph tables (thread id = run id), where they exist."""
    if not run_ids:
        return 0
    deleted = 0
    with connection.cursor() as cursor:
        for table in CHECKPOINT_TABLES:
            cursor.execute("SELECT to_regclass(%s)", [f"public.{table}"])
            row = cursor.fetchone()
            if row is None or row[0] is None:
                continue
            cursor.execute(
                f"DELETE FROM {table} WHERE thread_id = ANY(%s)",  # noqa: S608 (fixed names)
                [run_ids],
            )
            deleted += cursor.rowcount
    return deleted


def delete_everything(user: User, now: datetime | None = None) -> None:
    """Raises DeleteFailed (nothing deleted) if Storage won't delete the PDFs, or a run
    is still going."""
    when = now or timezone.now()
    if _is_going(Run.objects.filter(user=user), when):
        raise StillWorking
    paths = list(
        ResumeVersion.objects.filter(user=user)
        .exclude(pdf_path="")
        .values_list("pdf_path", flat=True)
    )
    try:
        storage.delete_objects(paths)
    except (storage.StorageError, storage.StorageNotConfigured) as exc:
        logger.warning("delete everything stopped at storage user_id=%s", user.pk)
        raise DeleteFailed from exc
    user_id = user.pk
    run_ids = [str(i) for i in Run.objects.filter(user=user).values_list("id", flat=True)]
    with transaction.atomic():
        free_uses.remember(user, when)
        _delete_checkpoints(run_ids)
        LlmUsageDaily.objects.filter(key_owner=str(user_id)).delete()
        # The Exa ledger outlives the account (referrers.models.ReferrerSearch.user), with
        # nothing but the domain, cost and time.
        ReferrerSearch.objects.filter(user=user).update(job=None, steps={})
        user.delete()
    logger.info("deleted everything user_id=%s", user_id)


def delete_job(user: User, user_job: UserJob, now: datetime) -> None:
    """Remove a job from the user's list, with everything Shortlist made for it. Raises
    JobBusy (a run is going) or JobDeleteFailed (Storage refused): nothing deleted."""
    job = user_job.job
    runs = Run.objects.filter(user=user, job=job)
    if _is_going(runs, now):
        raise JobBusy
    paths = list(
        ResumeVersion.objects.filter(user=user, job=job)
        .exclude(pdf_path="")
        .values_list("pdf_path", flat=True)
    )
    if paths:
        try:
            storage.delete_objects(paths)
        except (storage.StorageError, storage.StorageNotConfigured) as exc:
            logger.warning("delete job stopped at storage user_id=%s", user.pk)
            raise JobDeleteFailed from exc
    with transaction.atomic():
        if not still_has(user.pk, job.pk):
            return  # a second click: the first one deleted it, and gave its free run back
        # A button on its application may be adding to the history right now.
        list(Application.objects.select_for_update().filter(user=user, job=job).values("id"))
        run_ids = [str(i) for i in runs.values_list("id", flat=True)]
        # A free run held by a run with its fit report is used, not given back: the
        # report is what it pays for (security audit, 2026-12-09).
        held = runs.filter(trial_reserved=True, fit_report__isnull=True).count()
        applications = Application.objects.filter(user=user, job=job).values_list("id", flat=True)
        # Every notification that opens this job or its application: the page itself,
        # its parts (/check, #followups) included, or it would open a 404 afterwards.
        pages = [f"/jobs/{job.id}", *(f"/applications/{a}" for a in applications)]
        about = Q()
        for page in pages:
            about |= Q(url=page) | Q(url__startswith=f"{page}/") | Q(url__startswith=f"{page}#")
        Notification.objects.filter(user=user).filter(about).delete()
        _delete_checkpoints(run_ids)
        # The month's Exa ledger: kept, without the job.
        ReferrerSearch.objects.filter(user=user, job=job).update(job=None)
        if job.owner_id == user.pk:
            job.delete()  # everything for it goes with it (on_delete=CASCADE)
        else:
            for model in (
                Application,
                EmailContact,
                OutreachDraft,
                ReferrerCandidate,
                ResumeVersion,
                Run,
            ):
                model.objects.filter(user=user, job=job).delete()
            user_job.delete()
        if held:
            Profile.objects.filter(user=user).update(trial_runs_left=F("trial_runs_left") + held)
            request_cache.forget(("profile", user.pk))
    logger.info("deleted job user_id=%s job_id=%s", user.pk, job.pk)
