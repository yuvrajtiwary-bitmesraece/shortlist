"""The tracker's background tasks (spec 3.11, 3.13): the 10:15 IST follow-up pass, and
the 11:00 IST reminders (delta 2026-12-09)."""

import time
from datetime import datetime
from typing import Any

from django.tasks import task
from django.utils import timezone

from . import followups, reminders

TIME_BUDGET_S = 200  # of Vercel's 300: the rest goes to a fresh task


@task
def daily_followups(now: str = "") -> dict[str, Any]:
    """Everything due by `now` (an ISO time; empty: the current time). If time runs out,
    the rest goes to a new task with the same `now`, as long as this one got somewhere."""
    moment = datetime.fromisoformat(now) if now else timezone.now()
    result = followups.run_due(moment, deadline=time.monotonic() + TIME_BUDGET_S)
    if result.more and result.done:
        daily_followups.enqueue(now=moment.isoformat())
    return followups.summary(result)


@task
def daily_reminders(now: str = "") -> dict[str, Any]:
    """Notifications and emails for users with something new waiting (reminders.py)."""
    moment = datetime.fromisoformat(now) if now else timezone.now()
    result = reminders.run_daily(moment, deadline=time.monotonic() + TIME_BUDGET_S)
    if result.more and result.reminded:
        daily_reminders.enqueue(now=moment.isoformat())
    return reminders.summary(result)
