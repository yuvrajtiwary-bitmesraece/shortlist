# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Running one task row (spec 3.13), for `/internal/tasks/run` and the schedules.

Idempotent: a row that already succeeded isn't run again, and a second delivery of a
row that's running right now is acknowledged without running it twice. A row stuck in
RUNNING for longer than any function can live was cut off, so a retry runs it again.
Tasks themselves are written to be safe to run twice.

Only Shortlist's own tasks can run: the path must point at a `Task` under `shortlist.`.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.tasks.base import Task
from django.utils import timezone
from django.utils.module_loading import import_string

from .models import TaskRecord

logger = logging.getLogger(__name__)

STALE = timedelta(minutes=6)  # Vercel stops a function after 5

DONE = "done"  # ran now, or had already succeeded
BUSY = "busy"  # another delivery is running it
FAILED = "failed"  # it raised: QStash should retry
REFUSED = "refused"  # not a task we run: retrying won't help
MISSING = "missing"


@dataclass(frozen=True)
class Outcome:
    state: str
    value: Any = None


def resolve(path: str) -> Task | None:
    if not path.startswith("shortlist."):
        return None
    try:
        found = import_string(path)
    except ImportError:
        return None
    return found if isinstance(found, Task) else None


def _claim(record_id: UUID, now: datetime) -> tuple[TaskRecord | None, str]:
    with transaction.atomic():
        record = TaskRecord.objects.select_for_update().filter(pk=record_id).first()
        if record is None:
            return None, MISSING
        if record.status == TaskRecord.Status.SUCCESSFUL:
            return None, DONE
        running = record.status == TaskRecord.Status.RUNNING
        if running and record.started_at and now - record.started_at < STALE:
            return None, BUSY
        record.status = TaskRecord.Status.RUNNING
        record.attempts += 1
        record.started_at = now
        record.finished_at = None
        record.save(update_fields=["status", "attempts", "started_at", "finished_at"])
    return record, ""


def _finish(record: TaskRecord, status: str, error: str = "") -> None:
    TaskRecord.objects.filter(pk=record.pk).update(
        status=status, error=error[:300], finished_at=timezone.now()
    )


def run(record_id: UUID, now: datetime | None = None) -> Outcome:
    record, state = _claim(record_id, now or timezone.now())
    if record is None:
        return Outcome(state)
    task = resolve(record.task_path)
    if task is None:
        logger.warning("task refused path=%s", record.task_path[:200])
        _finish(record, TaskRecord.Status.FAILED, "refused: not a Shortlist task")
        return Outcome(REFUSED)
    try:
        value = task.call(*(record.args or []), **(record.kwargs or {}))
    except Exception as exc:
        name = f"{type(exc).__module__}.{type(exc).__qualname__}"
        logger.warning("task failed path=%s error=%s", record.task_path, name)
        _finish(record, TaskRecord.Status.FAILED, name)
        return Outcome(FAILED)
    _finish(record, TaskRecord.Status.SUCCESSFUL)
    return Outcome(DONE, value)
