# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Outreach drafts (spec 3.3, 3.8).

The AI service writes a run's connection note, referral request and cold email when
the resume is approved; web writes application answers. Nothing here is ever sent:
the user copies a draft or opens it in Gmail and sends it themselves.
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job
from shortlist.runs.models import Run


class OutreachDraft(models.Model):
    class Kind(models.TextChoices):
        CONNECTION_NOTE = "connection_note"
        REFERRAL_REQUEST = "referral_request"
        COLD_EMAIL = "cold_email"
        FOLLOWUP_EMAIL = "followup_email"
        FOLLOWUP_LINKEDIN = "followup_linkedin"
        APPLICATION_ANSWER = "application_answer"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="outreach_drafts"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="outreach_drafts")
    run = models.ForeignKey(
        Run, null=True, blank=True, on_delete=models.CASCADE, related_name="outreach_drafts"
    )
    kind = models.CharField(max_length=30, choices=Kind.choices)
    # A referrer (Block 6) once there is one; drafts for "Hi there" have none.
    candidate_id = models.UUIDField(null=True, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField()
    char_count = models.PositiveIntegerField(default=0)
    # Connection note: char_limit, premium, shortened. Cold email: max_words, word_count,
    # shortened, why_me, why_me_evidence_ids, why_me_left_out. Answer: question,
    # insufficient, evidence_ids, note.
    meta = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "outreach_drafts"
        indexes = [models.Index(fields=["user", "job", "kind"], name="outreach_user_job_kind")]

    def __str__(self) -> str:
        return f"{self.kind} {self.id}"
