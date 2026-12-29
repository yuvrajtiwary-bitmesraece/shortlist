# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The nightly clean-up (spec 3.3 retention, 3.13): 03:45 IST. Its queries also keep
Supabase's free project from pausing for inactivity.

What goes, and when:
- runs that stopped moving are closed (6 minutes without a new segment), and runs left
  waiting for an answer (a day if they hold a free run, else 30 days): runs/stale.py;
- run progress events after 30 days; LangGraph checkpoints of finished runs after 7;
- referrer candidates still only shown (or marked left) after 30 days, with the
  messages written for them, unless the user emailed them or asked them for a referral;
- work emails found for a user, after 30 days, unless the user applied to that job
  (decided 2026-12-07), with the emails written to them; what the public sources said
  about a company's email (company_mail) after 30; what users' emails showed about a
  domain's forms of address (mail_forms, counts only) a year after the last change;
- read notifications after 60 days;
- the embeddings of archived evidence (never searched again; the text stays for what
  cites it): delta 2026-12-09;
- a deleted account's free use (accounts/free_uses.py) that kept only that day's counts,
  after 2 days: one still holding fewer free runs stays until its email signs up again;
- rate-limit windows after 2 days; finished task rows after 30, unfinished ones after 2
  (a killed function never finishes them); QStash day counts,
  AI usage counts (llm_usage_daily) and Exa error counts after 90;
- EarlyBird: jobs nobody has in their inbox after 14 days; processed events after 7;
  dead letters after 30; link codes a day after they expire. (Pending alerts go after
  24 hours, in the consumer itself.)
- expired sign-in sessions (Django keeps them until something clears them).

Every step is a bounded DELETE, safe to run twice. Last, the demo account is built again
when it's 6 days old (accounts/demo.py), so no visitor waits for that.
"""

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection
from django.db.models import Exists, OuterRef, Q
from django.tasks import task
from django.utils import timezone

from shortlist.accounts import demo
from shortlist.accounts.models import FreeUse
from shortlist.common.db import drop_if_broken
from shortlist.common.models import RateCounter, WorkClaim
from shortlist.emails.models import CompanyMail, EmailContact, MailForm
from shortlist.integrations.earlybird.models import DeadLetter, LinkCode
from shortlist.jobs.models import Job, UserJob
from shortlist.ops.models import ProviderErrorDay
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import EvidenceItem
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.runs import stale
from shortlist.runs.models import LlmUsageDaily, RunEvent
from shortlist.tracker.models import Application, Notification
from shortlist.tracker.services import ASKED

from .models import QStashDay, TaskRecord

logger = logging.getLogger(__name__)

CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")
PERSON_KINDS = (
    OutreachDraft.Kind.CONNECTION_NOTE,
    OutreachDraft.Kind.REFERRAL_REQUEST,
    OutreachDraft.Kind.COLD_EMAIL,
)


CHECKPOINT_ROWS_PER_NIGHT = 50_000  # per table; what's left goes the next night


def _checkpoints(before: Any) -> int:
    """The AI service's LangGraph tables (thread id = run id). They exist only where
    `python -m shortlist_ai.setup_db` ran, so each is looked up first.

    It deletes checkpoint rows of finished runs straight away, a bounded number a night.
    It used to pick 5,000 finished runs first, unordered and never marked as cleaned:
    once more than 5,000 had finished, it kept picking runs already cleaned."""
    deleted = 0
    with connection.cursor() as cursor:
        for table in CHECKPOINT_TABLES:
            cursor.execute("SELECT to_regclass(%s)", [f"public.{table}"])
            row = cursor.fetchone()
            if row is None or row[0] is None:
                continue
            cursor.execute(
                f"DELETE FROM {table} WHERE ctid IN ("  # noqa: S608 (fixed names)
                f"SELECT t.ctid FROM {table} AS t JOIN runs AS r ON r.thread_id = t.thread_id "
                "WHERE r.status IN ('completed', 'failed', 'cancelled') AND r.finished_at < %s "
                "LIMIT %s)",
                [before, CHECKPOINT_ROWS_PER_NIGHT],
            )
            deleted += cursor.rowcount
            # Written by a run after its row was deleted: nothing else would find them.
            cursor.execute(
                f"DELETE FROM {table} WHERE ctid IN ("  # noqa: S608 (fixed names)
                f"SELECT t.ctid FROM {table} AS t WHERE NOT EXISTS "
                "(SELECT 1 FROM runs AS r WHERE r.thread_id = t.thread_id) LIMIT %s)",
                [CHECKPOINT_ROWS_PER_NIGHT],
            )
            deleted += cursor.rowcount
    return deleted


def _people(before: Any) -> int:
    """People the user never did anything with. Someone they emailed or asked stays while
    that's kept: their follow-up needs what was sent, and that they've left since."""
    emailed = EmailContact.objects.filter(candidate=OuterRef("pk"), sent_at__isnull=False)
    old = ReferrerCandidate.objects.filter(
        created_at__lt=before,
        status__in=[ReferrerCandidate.Status.SHOWN, ReferrerCandidate.Status.LEFT],
    ).exclude(Exists(emailed) | Q(before_left__in=ASKED))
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


def _stuck_tasks(now: Any) -> int:
    """Task rows a killed function left READY or RUNNING (nothing ever finishes them)."""
    return TaskRecord.objects.filter(
        status__in=[TaskRecord.Status.READY, TaskRecord.Status.RUNNING],
        enqueued_at__lt=now - timedelta(days=2),
    ).delete()[0]


@task
def maintenance() -> dict[str, int]:
    now = timezone.now()
    days = timedelta(days=1)
    steps: dict[str, Callable[[], int]] = {
        # First, so their checkpoints can go too once they're a week old.
        "stale_runs": lambda: stale.expire_stale(now),
        "unanswered_runs": lambda: stale.expire_unanswered(now),
        "run_events": lambda: RunEvent.objects.filter(created_at__lt=now - 30 * days).delete()[0],
        "checkpoints": lambda: _checkpoints(now - 7 * days),
        "referrer_candidates": lambda: _people(now - 30 * days),
        "email_contacts": lambda: _emails(now - 30 * days),
        "company_mail": lambda: CompanyMail.objects.filter(checked_at__lt=now - 30 * days).delete()[
            0
        ],
        # Exa spend of deleted accounts: only this month's counts against the budget.
        "deleted_users_searches": lambda: ReferrerSearch.objects.filter(
            user__isnull=True, created_at__lt=now - 62 * days
        ).delete()[0],
        "mail_forms": lambda: MailForm.objects.filter(updated_at__lt=now - 365 * days).delete()[0],
        "notifications": lambda: Notification.objects.filter(read_at__lt=now - 60 * days).delete()[
            0
        ],
        "archived_embeddings": lambda: EvidenceItem.objects.filter(
            archived_at__isnull=False, embedding__isnull=False
        ).update(embedding=None, embedding_model=""),
        "rate_counters": lambda: RateCounter.objects.filter(
            window_start__lt=now - 2 * days
        ).delete()[0],
        # Claims left by a function stopped mid-search (common/locks.py): lapsed anyway.
        "work_claims": lambda: WorkClaim.objects.filter(until__lt=now - days).delete()[0],
        "free_uses": lambda: FreeUse.objects.filter(
            trial_runs_left__gte=settings.TRIAL_RUNS_PER_USER, updated_at__lt=now - 2 * days
        ).delete()[0],
        "task_results": lambda: TaskRecord.objects.filter(finished_at__lt=now - 30 * days).delete()[
            0
        ],
        "stuck_tasks": lambda: _stuck_tasks(now),
        "qstash_days": lambda: QStashDay.objects.filter(day__lt=(now - 90 * days).date()).delete()[
            0
        ],
        "provider_error_days": lambda: ProviderErrorDay.objects.filter(
            day__lt=(now - 90 * days).date()
        ).delete()[0],
        "llm_usage_days": lambda: LlmUsageDaily.objects.filter(
            pacific_date__lt=(now - 90 * days).date()
        ).delete()[0],
        "earlybird_jobs": lambda: _earlybird_jobs(now - 14 * days),
        "processed_events": lambda: _processed_events(now - 7 * days),
        "dead_letters": lambda: DeadLetter.objects.filter(created_at__lt=now - 30 * days).delete()[
            0
        ],
        "link_codes": lambda: LinkCode.objects.filter(expires_at__lt=now - days).delete()[0],
        "sessions": lambda: Session.objects.filter(expire_date__lt=now).delete()[0],
        "demo_rebuilt": lambda: demo.refresh(now),
    }
    done: dict[str, int] = {}
    failed: list[Exception] = []
    for name, step in steps.items():
        try:
            done[name] = step()
        except Exception as exc:  # the other steps don't wait a day for this one
            logger.exception("clean-up step failed step=%s", name)
            drop_if_broken()
            failed.append(exc)
    if failed:  # still a failed task, so the cron's answer says so
        raise ExceptionGroup("clean-up steps failed", failed)
    return done
