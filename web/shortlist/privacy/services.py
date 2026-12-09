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
The view then signs them out. The log keeps only the user id and that it happened.
"""

import logging
from datetime import datetime
from typing import Any

from django.db import connection, transaction
from django.db.models import Model, QuerySet

from shortlist.accounts.models import User
from shortlist.emails.models import EmailContact
from shortlist.integrations.earlybird.models import EarlyBirdLink
from shortlist.jobs.models import UserJob
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry
from shortlist.referrers.models import ReferrerCandidate
from shortlist.resumes import storage
from shortlist.resumes.models import ResumeVersion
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


class DeleteFailed(Exception):
    """Storage didn't delete the user's files; nothing else was deleted."""

    message = (
        "We couldn't delete your PDF files just now, so nothing was deleted. "
        "Please try again in a minute."
    )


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
        "email_contacts": _rows(
            EmailContact.objects.filter(user=user).order_by("created_at"), exclude=("user",)
        ),
        "applications": [
            {
                **_fields(application, exclude=("user",)),
                "events": _rows(
                    ApplicationEvent.objects.filter(application=application).order_by("created_at")
                ),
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


def delete_everything(user: User) -> None:
    """Raises DeleteFailed (nothing deleted) if Storage won't delete the PDFs."""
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
        _delete_checkpoints(run_ids)
        LlmUsageDaily.objects.filter(key_owner=str(user_id)).delete()
        user.delete()
    logger.info("deleted everything user_id=%s", user_id)
