"""The nightly clean-up (spec 3.3 retention, 3.13): 03:45 IST. Its queries also keep
Supabase's free project from pausing for inactivity.

What goes, and when:
- run progress events after 30 days; LangGraph checkpoints of finished runs after 7;
- referrer candidates still only shown (or marked left) after 30 days, with the
  messages written for them;
- work emails found for a user, after 30 days, unless the user applied to that job
  (decided 2026-12-07), with the emails written to them; what the public sources said
  about a company's email (company_mail) after 30; what users' emails showed about a
  domain's forms of address (mail_forms, counts only) a year after the last change;
- read notifications after 60 days;
- rate-limit windows after 2 days; finished task rows after 30; QStash day counts,
  AI usage counts (llm_usage_daily) and PDL/Exa error counts after 90;
- EarlyBird: jobs nobody has in their inbox after 14 days; processed events after 7;
  dead letters after 30; link codes a day after they expire. (Pending alerts go after
  24 hours, in the consumer itself.)
- expired sign-in sessions (Django keeps them until something clears them).

Every step is a bounded DELETE, safe to run twice.
"""

from datetime import timedelta
from typing import Any

from django.contrib.sessions.models import Session
from django.db import connection
from django.db.models import Exists, OuterRef
from django.tasks import task
from django.utils import timezone

from shortlist.common.models import RateCounter
from shortlist.emails.models import CompanyMail, EmailContact, MailForm
from shortlist.integrations.earlybird.models import DeadLetter, LinkCode
from shortlist.jobs.models import Job, UserJob
from shortlist.ops.models import ProviderErrorDay
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers.models import ReferrerCandidate
from shortlist.runs.models import LlmUsageDaily, Run, RunEvent
from shortlist.tracker.models import Application, Notification

from .models import QStashDay, TaskRecord

CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")
PERSON_KINDS = (
    OutreachDraft.Kind.CONNECTION_NOTE,
    OutreachDraft.Kind.REFERRAL_REQUEST,
    OutreachDraft.Kind.COLD_EMAIL,
)


def _checkpoints(before: Any) -> int:
    """The AI service's LangGraph tables (thread id = run id). They exist only where
    `python -m shortlist_ai.setup_db` ran, so each is looked up first."""
    finished = [str(i) for i in Run.objects.filter(
        status__in=[Run.Status.COMPLETED, Run.Status.FAILED, Run.Status.CANCELLED],
        finished_at__lt=before,
    ).values_list("id", flat=True)[:5000]]  # fmt: skip
    if not finished:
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
                [finished],
            )
            deleted += cursor.rowcount
    return deleted


def _people(before: Any) -> int:
    old = ReferrerCandidate.objects.filter(
        created_at__lt=before,
        status__in=[ReferrerCandidate.Status.SHOWN, ReferrerCandidate.Status.LEFT],
    )
    ids = list(old.values_list("id", flat=True)[:5000])
    OutreachDraft.objects.filter(candidate_id__in=ids, kind__in=PERSON_KINDS).delete()
    return ReferrerCandidate.objects.filter(id__in=ids).delete()[0]


def _emails(before: Any) -> int:
    applied = Application.objects.filter(user_id=OuterRef("user_id"), job_id=OuterRef("job_id"))
    old = EmailContact.objects.filter(created_at__lt=before).exclude(Exists(applied))
    ids = [str(i) for i in old.values_list("id", flat=True)[:5000]]
    OutreachDraft.objects.filter(
        kind=OutreachDraft.Kind.COLD_EMAIL, meta__email_contact_id__in=ids
    ).delete()
    return EmailContact.objects.filter(id__in=ids).delete()[0]


def _earlybird_jobs(before: Any) -> int:
    """Shared EarlyBird jobs that never reached anyone's inbox (or left every inbox)."""
    in_an_inbox = UserJob.objects.filter(job_id=OuterRef("pk"))
    ids = list(
        Job.objects.filter(source=Job.Source.EARLYBIRD, owner__isnull=True, created_at__lt=before)
        .exclude(Exists(in_an_inbox))
        .values_list("id", flat=True)[:5000]
    )
    return Job.objects.filter(id__in=ids).delete()[0]


def _processed_events(before: Any) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM processed_events WHERE ctid IN (SELECT ctid FROM processed_events "
            "WHERE processed_at < %s LIMIT 20000)",
            [before],
        )
        return cursor.rowcount


@task
def maintenance() -> dict[str, int]:
    now = timezone.now()
    days = timedelta(days=1)
    return {
        "run_events": RunEvent.objects.filter(created_at__lt=now - 30 * days).delete()[0],
        "checkpoints": _checkpoints(now - 7 * days),
        "referrer_candidates": _people(now - 30 * days),
        "email_contacts": _emails(now - 30 * days),
        "company_mail": CompanyMail.objects.filter(checked_at__lt=now - 30 * days).delete()[0],
        "mail_forms": MailForm.objects.filter(updated_at__lt=now - 365 * days).delete()[0],
        "notifications": Notification.objects.filter(read_at__lt=now - 60 * days).delete()[0],
        "rate_counters": RateCounter.objects.filter(window_start__lt=now - 2 * days).delete()[0],
        "task_results": TaskRecord.objects.filter(finished_at__lt=now - 30 * days).delete()[0],
        "qstash_days": QStashDay.objects.filter(day__lt=(now - 90 * days).date()).delete()[0],
        "provider_error_days": ProviderErrorDay.objects.filter(
            day__lt=(now - 90 * days).date()
        ).delete()[0],
        "llm_usage_days": LlmUsageDaily.objects.filter(
            pacific_date__lt=(now - 90 * days).date()
        ).delete()[0],
        "earlybird_jobs": _earlybird_jobs(now - 14 * days),
        "processed_events": _processed_events(now - 7 * days),
        "dead_letters": DeadLetter.objects.filter(created_at__lt=now - 30 * days).delete()[0],
        "link_codes": LinkCode.objects.filter(expires_at__lt=now - days).delete()[0],
        "sessions": Session.objects.filter(expire_date__lt=now).delete()[0],
    }
