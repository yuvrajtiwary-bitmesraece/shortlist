# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tailored resume versions (spec 3.3, 3.6, 3.7).

The AI service writes a `draft` when the review starts and turns it `approved` once
the PDF is rendered and stored. Django owns the table; the web service reads it for
the review screen, the download and the share link.
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job
from shortlist.runs.models import Run


class ResumeVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft"
        APPROVED = "approved"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="resume_versions"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="resume_versions")
    # One version per run: the AI service upserts on it.
    run = models.OneToOneField(Run, on_delete=models.CASCADE, related_name="resume_version")
    status = models.CharField(max_length=20, choices=Status.choices)
    # {"sections": [{"kind", "items": [{…, "bullets": [{id, text, evidence_ids,
    #   original_text, change}]}]}], "skills": [...], "education": [...], "achievements": [...]}
    content = models.JSONField(default=dict)
    verification = models.JSONField(default=dict)  # per-bullet findings
    critic = models.JSONField(default=dict)  # coverage, budget, style
    pdf_path = models.CharField(max_length=500, blank=True)  # object key in the bucket
    pdf_sha256 = models.CharField(max_length=64, blank=True)
    pages = models.PositiveSmallIntegerField(null=True, blank=True)
    share_token = models.CharField(max_length=22, null=True, blank=True, unique=True)
    share_enabled = models.BooleanField(default=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "resume_versions"
        indexes = [
            models.Index(fields=["user", "job", "-created_at"], name="resumes_user_job_recent")
        ]

    def __str__(self) -> str:
        return f"resume {self.id} ({self.status})"

    @property
    def file_name(self) -> str:
        return self.pdf_path.rsplit("/", 1)[-1]
