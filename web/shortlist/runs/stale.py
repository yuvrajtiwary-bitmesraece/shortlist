# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Runs nobody will finish (delta 2026-12-09).

A run stays "running" when the AI function that ran it was stopped (Vercel ends any
function at 300 s) or froze after the browser left. The AI service closes such a run
only when the same user starts another one (ai/shortlist_ai/sql.py, EXPIRE_STALE_RUNS),
so until then the job page's polling fallback asked about it every 1.5 s, forever.
Web now closes it too, with the AI service's rule and wording: queued or running, and
no segment started for 6 minutes (10 until 2026-12-29). A reserved free run goes back, as there.

The nightly clean-up also closes runs left waiting for an answer: after a day if they
hold a free run (the AI service's rule), and after 30 days otherwise, so their
checkpoints can go. A run waiting at the deal-breaker question already has its fit
report, which is what a free run pays for, so that free run is used, not given back
(security audit, 2026-12-09: refunds after the fit check meant fit checks without end).
"""

from collections import Counter
from datetime import datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import F, Q, QuerySet

from shortlist.common import request_cache
from shortlist.profiles.models import Profile

from .models import FitReport, Run

STALE_RUN_S = 360  # ai/shortlist_ai/runs/runner.py STALE_RUN_S
UNANSWERED_S = 86_400  # ...UNANSWERED_S: a free run waits a day for an answer
ABANDONED = timedelta(days=30)  # any other run waiting for an answer

STALE = "This run stopped unexpectedly. Please start it again."  # runner.py STALE
UNANSWERED = "This run waited a day for your answer, so it stopped. Its fit report stays."
LEFT = "This run waited 30 days for your answer, so it stopped. Start it again any time."


def _started_before(moment: datetime) -> Q:
    return Q(started_at__lt=moment) | Q(started_at__isnull=True, created_at__lt=moment)


def is_stale(run: Run, now: datetime) -> bool:
    started = run.started_at or run.created_at
    return run.status in Run.ACTIVE and started < now - timedelta(seconds=STALE_RUN_S)


def _close(
    runs: QuerySet[Run],
    status: str,
    code: str,
    message: str,
    now: datetime,
    *,
    waited: bool = False,
) -> int:
    """Close `runs`. A free run they hold goes back, except, with `waited` (runs
    left waiting for the user), when the run already has its fit report."""
    with transaction.atomic():
        closing = list(runs.select_for_update(of=("self",)).only("id", "user_id", "trial_reserved"))
        if not closing:
            return 0
        held = [run.id for run in closing if run.trial_reserved]
        reported = (
            set(FitReport.objects.filter(run_id__in=held).values_list("run_id", flat=True))
            if waited and held
            else set()
        )
        Run.objects.filter(id__in=[run.id for run in closing]).update(
            status=status,
            error_code=code,
            error_message=message,
            finished_at=now,
            trial_reserved=False,
        )
        refunds = Counter(
            run.user_id for run in closing if run.trial_reserved and run.id not in reported
        )
        for user_id, count in refunds.items():
            Profile.objects.filter(user_id=user_id).update(
                trial_runs_left=F("trial_runs_left") + count
            )
            request_cache.forget(("profile", user_id))
    return len(closing)


def expire_stale(now: datetime, *, run_id: UUID | None = None) -> int:
    """Close queued or running runs that stopped moving (just `run_id`, if given)."""
    runs = Run.objects.filter(
        _started_before(now - timedelta(seconds=STALE_RUN_S)), status__in=Run.ACTIVE
    )
    if run_id is not None:
        runs = runs.filter(id=run_id)
    return _close(runs, Run.Status.FAILED, "stale", STALE, now)


def expire_unanswered(now: datetime) -> int:
    """Close runs left waiting for an answer: a day with a free run, else 30 days."""
    waiting = Run.objects.filter(status=Run.Status.AWAITING_INPUT)
    a_day = now - timedelta(seconds=UNANSWERED_S)
    day = waiting.filter(_started_before(a_day), trial_reserved=True)
    month = waiting.filter(_started_before(now - ABANDONED), trial_reserved=False)
    closed = _close(day, Run.Status.CANCELLED, "unanswered", UNANSWERED, now, waited=True)
    return closed + _close(month, Run.Status.CANCELLED, "unanswered", LEFT, now)
