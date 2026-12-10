# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Background work (spec 3.13): each queued task's row, and how many QStash messages
were delivered each day (the shared free plan allows 1,000; Shortlist's budget is 250).
"""

from django.db import models

from shortlist.common.ids import uuid7


class TaskRecord(models.Model):
    """One enqueued task (spec 3.3 `task_results`). QStash's message carries only this
    row's id; the arguments stay here."""

    class Status(models.TextChoices):
        READY = "READY"
        RUNNING = "RUNNING"
        SUCCESSFUL = "SUCCESSFUL"
        FAILED = "FAILED"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    task_path = models.CharField(max_length=200)
    args = models.JSONField(default=list, blank=True)
    kwargs = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.READY)
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)  # the exception's class only
    qstash_message_id = models.CharField(max_length=100, blank=True)
    run_after = models.DateTimeField(null=True, blank=True)
    enqueued_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "task_results"
        indexes = [models.Index(fields=["status", "enqueued_at"], name="task_results_status")]

    def __str__(self) -> str:
        return f"{self.task_path} {self.status}"


class QStashDay(models.Model):
    """QStash deliveries we received on one UTC day: each is a billed message (spec 3.13)."""

    day = models.DateField(primary_key=True)
    messages = models.PositiveIntegerField(default=0)
    warned_at = models.DateTimeField(null=True, blank=True)  # admins told once a day

    class Meta:
        db_table = "qstash_usage_daily"

    def __str__(self) -> str:
        return f"{self.day} {self.messages}"
