# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Django Tasks on QStash (spec 3.13).

Django 6.1's Tasks framework only enqueues; something else has to run the work. Here
`enqueue()` stores a `task_results` row and asks QStash to POST its id to
`/internal/tasks/run` (signed), which runs it. Checked against Django 6.1.4's
`BaseTaskBackend` and `ImmediateBackend` source.

- defer (`run_after`): yes, up to 7 days ahead (QStash's free-plan limit).
- get_result: yes, from the row.
- async tasks, priorities: no.

The message is published once the surrounding transaction commits, so QStash never
asks for a row that isn't there yet; it carries only the row's id, never arguments.
Local development and tests use Django's ImmediateBackend (TASKS_BACKEND=immediate).
"""

import logging
from typing import Any
from uuid import UUID

from django.db import transaction
from django.tasks.backends.base import BaseTaskBackend
from django.tasks.base import Task, TaskError, TaskResult, TaskResultStatus
from django.tasks.exceptions import InvalidTask, TaskResultDoesNotExist
from django.utils import timezone
from django.utils.module_loading import import_string

from . import qstash
from .models import TaskRecord

logger = logging.getLogger(__name__)

RUN_PATH = "/internal/tasks/run"
WORKER = "qstash"


class QStashBackend(BaseTaskBackend):
    supports_defer = True
    supports_get_result = True
    supports_async_task = False
    supports_priority = False

    def enqueue(self, task: Task, args: Any, kwargs: Any) -> TaskResult:
        self.validate_task(task)
        now = timezone.now()
        if task.run_after is not None and task.run_after - now > qstash.MAX_DELAY:
            raise InvalidTask("QStash's free plan can delay a task by at most 7 days.")
        record = TaskRecord.objects.create(
            task_path=task.module_path,
            args=list(args),
            kwargs=dict(kwargs),
            run_after=task.run_after,
        )
        transaction.on_commit(lambda: publish(record))
        return to_result(record, task, self.alias)

    def get_result(self, result_id: str) -> TaskResult:
        try:
            record = TaskRecord.objects.get(pk=UUID(str(result_id)))
        except (ValueError, TaskRecord.DoesNotExist) as exc:
            raise TaskResultDoesNotExist(result_id) from exc
        task = import_string(record.task_path)
        if not isinstance(task, Task):
            raise TaskResultDoesNotExist(result_id)
        return to_result(record, task, self.alias)


def publish(record: TaskRecord) -> None:
    """Hand the row to QStash. If QStash can't take it, the row is marked FAILED (and
    shows on /status) rather than the caller's request failing."""
    delay = None
    if record.run_after is not None:
        delay = max(0, int((record.run_after - timezone.now()).total_seconds()))
    try:
        response = qstash.client().message.publish_json(
            url=qstash.endpoint(RUN_PATH),
            body={"result_id": str(record.pk)},
            retries=qstash.RETRIES,
            deduplication_id=str(record.pk),
            delay=delay or None,
        )
    except Exception as exc:
        logger.warning(
            "qstash publish failed task=%s error=%s", record.task_path, type(exc).__name__
        )
        TaskRecord.objects.filter(pk=record.pk).update(
            status=TaskRecord.Status.FAILED,
            error=f"publish: {type(exc).__name__}"[:300],
            finished_at=timezone.now(),
        )
        return
    message_id = getattr(response, "message_id", "") or ""
    TaskRecord.objects.filter(pk=record.pk).update(qstash_message_id=str(message_id)[:100])


def to_result(record: TaskRecord, task: Task, alias: str) -> TaskResult:
    errors = []
    if record.error:
        errors.append(TaskError(exception_class_path=record.error.split(":")[0], traceback=""))
    return TaskResult(
        task=task,
        id=str(record.pk),
        status=TaskResultStatus(record.status),
        enqueued_at=record.enqueued_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        last_attempted_at=record.started_at,
        args=list(record.args or []),
        kwargs=dict(record.kwargs or {}),
        backend=alias,
        errors=errors,
        worker_ids=[WORKER] * record.attempts,
    )
