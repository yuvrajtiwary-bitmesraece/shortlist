"""The tracker's background task (spec 3.11, 3.13): the 10:15 IST schedule runs it."""

import time
from datetime import datetime
from typing import Any

from django.tasks import task
from django.utils import timezone

from . import followups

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
