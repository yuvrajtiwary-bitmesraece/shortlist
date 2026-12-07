"""Referrer searches and the people they found (spec 3.3, 3.9).

Only what the card shows is stored: name, current title, levels, role, the company
website, two dates, whether they share the user's college, and their public LinkedIn
URL (or, for someone found by web search, their public profile's URL). Never an email,
phone number or address. People still `shown` or `left` are
deleted after 30 days (daily maintenance task).
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job


class ReferrerSearch(models.Model):
    class Kind(models.TextChoices):
        FIND = "find"  # the first 5, or "Refresh" for 5 new people
        REPLACE = "replace"  # 1 person for someone who left

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrer_searches"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="referrer_searches")
    company_domain = models.CharField(max_length=200)
    # {"kind": "find" | "replace", "slots": 5, "steps": [{"step", "verified_days", "size",
    # "returned"}], "stopped": "" | "error" | "slow"}
    steps = models.JSONField(default=dict)
    credits_used = models.PositiveSmallIntegerField(default=0)
    # "pdl" (the user's own key) or "exa" (Shortlist's key, paid from a monthly budget).
    provider = models.CharField(max_length=20, default="pdl")
    cost_usd_micros = models.PositiveIntegerField(default=0)  # Exa's cost, in $0.000001
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "referrer_searches"
        indexes = [
            models.Index(fields=["user", "job", "-created_at"], name="referrer_searches_latest")
        ]

    def __str__(self) -> str:
        return f"{self.company_domain} {self.created_at:%Y-%m-%d}"

    @property
    def kind(self) -> str:
        return str((self.steps or {}).get("kind") or self.Kind.FIND)


class ReferrerCandidate(models.Model):
    class Bucket(models.TextChoices):
        ALUMNI = "alumni"
        TENURE_SAME_ROLE = "tenure_same_role"
        SAME_ROLE = "same_role"
        HR_CITY = "hr_city"
        LONGEST = "longest"

    class Status(models.TextChoices):
        SHOWN = "shown"
        LEFT = "left"
        REQUEST_SENT = "request_sent"
        ACCEPTED = "accepted"
        MESSAGED = "messaged"
        REFERRED = "referred"
        DECLINED = "declined"

    # Statuses the user set while working with someone: they stay on the card after a
    # Refresh. ("left" doesn't: those people are gone.)
    TRACKED = (Status.REQUEST_SENT, Status.ACCEPTED, Status.MESSAGED, Status.REFERRED)

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    search = models.ForeignKey(ReferrerSearch, on_delete=models.CASCADE, related_name="candidates")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrer_candidates"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="referrer_candidates")
    provider = models.CharField(max_length=20, default="pdl")
    provider_person_id = models.CharField(max_length=100)
    full_name = models.CharField(max_length=200)
    job_title = models.CharField(max_length=200, blank=True)
    title_levels = ArrayField(models.CharField(max_length=20), default=list, blank=True)
    role = models.CharField(max_length=60, blank=True)  # PDL sub-role, or role if none
    company_domain = models.CharField(max_length=200, blank=True)
    job_start_date = models.DateField(null=True, blank=True)
    job_last_verified = models.DateField(null=True, blank=True)
    alumni = models.BooleanField(default=False)
    linkedin_url = models.URLField(max_length=300, blank=True)
    profile_url = models.URLField(max_length=500, blank=True)  # when it isn't LinkedIn
    bucket = models.CharField(max_length=20, choices=Bucket.choices)
    rank = models.PositiveSmallIntegerField(default=0)
    reasons = ArrayField(models.CharField(max_length=80), default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SHOWN)
    status_changed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "referrer_candidates"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "job", "provider_person_id"], name="referrer_candidates_unique"
            )
        ]
        indexes = [
            models.Index(fields=["user", "job", "status"], name="referrer_candidates_job"),
        ]

    def __str__(self) -> str:
        return self.full_name
