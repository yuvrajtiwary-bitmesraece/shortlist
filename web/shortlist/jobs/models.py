# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Jobs (spec 3.3, 3.5).

A job holds the posting itself. Pasted jobs belong to one user (`owner`); EarlyBird
jobs (Block 10) are shared, so they're parsed once for everyone. `user_jobs` links a
user to a job and carries that user's status for it.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from shortlist.common.ids import uuid7

DESCRIPTION_MAX = 12_000


class Job(models.Model):
    class Source(models.TextChoices):
        PASTE = "paste"
        URL = "url"
        EARLYBIRD = "earlybird"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    source = models.CharField(max_length=20, choices=Source.choices)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="owned_jobs",
    )
    eb_posting_id = models.CharField(max_length=100, null=True, blank=True, unique=True)
    title = models.CharField(max_length=300, blank=True)
    company = models.CharField(max_length=200, blank=True)
    company_domain = models.CharField(max_length=200, blank=True)
    location_raw = models.CharField(max_length=300, blank=True)
    url = models.URLField(max_length=2000, blank=True)
    description = models.TextField()  # ≤ DESCRIPTION_MAX characters (checked on input)
    description_sha256 = models.CharField(max_length=64)
    parsed = models.JSONField(null=True, blank=True)  # written by the AI service
    parsed_model = models.CharField(max_length=100, blank=True)
    parsed_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "jobs"
        constraints = [
            # The same text pasted twice by one user is one job.
            models.UniqueConstraint(
                fields=["owner", "description_sha256"],
                condition=Q(owner__isnull=False),
                name="jobs_owner_text_unique",
            )
        ]

    def __str__(self) -> str:
        return self.display_title

    # The column first: lists defer `parsed` (what the parser read from the whole post),
    # and touching it on one row loads it for every row (Django 6.1 FETCH_PEERS).
    @property
    def display_title(self) -> str:
        title = str(self.title or (self.parsed or {}).get("title") or "")
        return title.rstrip(" |·–-") or "Untitled job"  # "Engineer | Pre-sales |" on some posts

    @property
    def display_company(self) -> str:
        return self.company or (self.parsed or {}).get("company") or ""


class UserJob(models.Model):
    class Origin(models.TextChoices):
        PASTE = "paste"
        EARLYBIRD = "earlybird"

    class Status(models.TextChoices):
        NEW = "new"
        SKIPPED = "skipped"
        PREPARING = "preparing"
        PREPARED = "prepared"
        APPLIED = "applied"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="user_jobs"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="user_jobs")
    origin = models.CharField(max_length=20, choices=Origin.choices)
    eb_alert_id = models.CharField(max_length=100, null=True, blank=True, unique=True)
    eb_score = models.SmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    # This user's deal-breakers for the job, as the AI service last worked them out
    # (jobs/services.load_details), and the profile version they came from: on a parsed
    # job its rules give the same list until the profile changes, so the job page needn't
    # ask again (or wake the AI service) on every visit.
    knockouts = models.JSONField(null=True, blank=True)
    knockouts_for = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "user_jobs"
        constraints = [
            models.UniqueConstraint(fields=["user", "job"], name="user_jobs_user_job_unique")
        ]
        indexes = [models.Index(fields=["user", "-created_at"], name="user_jobs_inbox")]

    def __str__(self) -> str:
        return f"{self.user_id} → {self.job_id}"
