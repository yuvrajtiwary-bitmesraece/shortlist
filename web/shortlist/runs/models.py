# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Agent runs, their event timeline and fit reports (spec 3.3, 3.6).

Django owns these tables; the AI service writes the rows (sql.py there), and web reads
them to render the job page, the polling fallback and the fit report.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job


class Run(models.Model):
    class Kind(models.TextChoices):
        APPLICATION = "application"
        FOLLOWUP = "followup"

    class Billing(models.TextChoices):
        TRIAL = "trial"
        OWN_KEY = "own_key"
        OWNER = "owner"

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        AWAITING_INPUT = "awaiting_input"
        COMPLETED = "completed"
        FAILED = "failed"
        CANCELLED = "cancelled"

    ACTIVE = (Status.QUEUED, Status.RUNNING)
    FINISHED = (Status.COMPLETED, Status.FAILED, Status.CANCELLED)
    # error_code values set by runs/stale.py, the AI service's EXPIRE_STALE_RUNS and
    # EarlyBird's autoprepare.py, not by the run itself.
    CLOSED_FROM_OUTSIDE = ("stale", "unanswered", "publish", "background")

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="runs"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="runs")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.APPLICATION)
    billing = models.CharField(max_length=20, choices=Billing.choices)
    status = models.CharField(max_length=20, choices=Status.choices)
    thread_id = models.CharField(max_length=100)  # LangGraph checkpoint thread (= run id)
    trial_reserved = models.BooleanField(default=False)
    # The free run this run reserved was used (the fit report or the review screen came
    # out), so retrying it takes no other. The AI service sets it; the database default
    # covers its inserts, which don't name the column.
    trial_used = models.BooleanField(default=False, db_default=False)
    llm_calls = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.CharField(max_length=300, blank=True)  # shown to the user
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "runs"
        constraints = [
            # One queued or running run per user; the database enforces it under races.
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(status__in=["queued", "running"]),
                name="runs_one_active_per_user",
            )
        ]
        indexes = [models.Index(fields=["user", "job", "-created_at"], name="runs_user_job_recent")]

    def __str__(self) -> str:
        return f"run {self.id} ({self.status})"

    @property
    def is_finished(self) -> bool:
        return self.status in self.FINISHED

    @property
    def closed_because(self) -> str:
        """Why a run ended without its own last event: it stopped moving, nobody answered
        it, or it never started. The timeline doesn't say, so the page has to."""
        return self.error_message if self.error_code in self.CLOSED_FROM_OUTSIDE else ""


class RunEvent(models.Model):
    class Type(models.TextChoices):
        STEP_STARTED = "step_started"
        STEP_FINISHED = "step_finished"
        PROGRESS = "progress"
        WARNING = "warning"
        ERROR = "error"
        AWAITING_INPUT = "awaiting_input"
        COMPLETED = "completed"

    id = models.BigAutoField(primary_key=True)
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="events")
    seq = models.PositiveIntegerField()
    type = models.CharField(max_length=20, choices=Type.choices)
    step = models.CharField(max_length=40, blank=True)
    message = models.CharField(max_length=300, blank=True)  # short and user-facing
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "run_events"
        constraints = [models.UniqueConstraint(fields=["run", "seq"], name="run_events_run_seq")]

    def __str__(self) -> str:
        return f"{self.run_id} #{self.seq} {self.type}"


class FitReport(models.Model):
    class Recommendation(models.TextChoices):
        APPLY = "apply"
        STRETCH = "stretch"
        SKIP = "skip"

    run = models.OneToOneField(
        Run, primary_key=True, on_delete=models.CASCADE, related_name="fit_report"
    )
    score = models.PositiveSmallIntegerField()  # 0–100, computed in code
    # [{id, text, kind: must|nice, status: proven|partial|missing, evidence_ids, note}]
    requirements = models.JSONField(default=list)
    knockouts = models.JSONField(default=list)  # [{type, detail, severity}]
    recommendation = models.CharField(max_length=20, choices=Recommendation.choices)
    summary = models.TextField(blank=True)

    class Meta:
        db_table = "fit_reports"

    def __str__(self) -> str:
        return f"fit {self.score} for {self.run_id}"


class LlmUsageDaily(models.Model):
    """Gemini requests per Pacific day, per key and model (spec 3.3, 3.12). The AI
    service adds to it after every call it makes; web reads it to show what's left.

    `key_owner` is "app" for Shortlist's own key, or the user's id for their own key.
    Embedding models have "embedding" in their id, which is how the two daily budgets
    (generation and embeddings) are told apart.
    """

    APP = "app"

    id = models.BigAutoField(primary_key=True)
    pacific_date = models.DateField()
    key_owner = models.CharField(max_length=40)
    model = models.CharField(max_length=100)
    requests = models.PositiveIntegerField(default=0)
    input_tokens = models.BigIntegerField(default=0)
    output_tokens = models.BigIntegerField(default=0)

    class Meta:
        db_table = "llm_usage_daily"
        constraints = [
            models.UniqueConstraint(
                fields=["pacific_date", "key_owner", "model"], name="llm_usage_daily_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.pacific_date} {self.key_owner} {self.model}: {self.requests}"
