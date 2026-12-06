"""Work emails Hunter found for the user (spec 3.3, 3.10).

Only what the card shows: the address, the person's name and position (so the user can
pick an HR person and the email greets them), Hunter's confidence and verification.
Stored only after the user clicks, once per person (or per job for HR): clicking again
costs nothing.
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job
from shortlist.referrers.models import ReferrerCandidate


class EmailContact(models.Model):
    class Source(models.TextChoices):
        FINDER = "hunter_finder"  # "Find email" on a person
        DOMAIN = "hunter_domain"  # "Find HR emails" for the job

    class Verification(models.TextChoices):
        UNKNOWN = "unknown", "Not checked"
        VALID = "valid", "Verified"
        RISKY = "risky", "Can't be sure"
        INVALID = "invalid", "Doesn't exist"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_contacts"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="email_contacts")
    candidate = models.ForeignKey(
        ReferrerCandidate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="email_contacts",
    )
    email = models.EmailField(max_length=254)
    full_name = models.CharField(max_length=200, blank=True)
    position = models.CharField(max_length=200, blank=True)
    confidence = models.PositiveSmallIntegerField(null=True, blank=True)  # 0-100, Hunter's
    source = models.CharField(max_length=20, choices=Source.choices)
    verification = models.CharField(
        max_length=10, choices=Verification.choices, default=Verification.UNKNOWN
    )
    # "I sent it" (spec flow 7): the tracker's email channel and who gets a follow-up.
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "email_contacts"
        constraints = [
            models.UniqueConstraint(fields=["user", "job", "email"], name="email_contacts_unique")
        ]
        indexes = [models.Index(fields=["user", "job"], name="email_contacts_job")]

    def __str__(self) -> str:
        return f"{self.source} {self.id}"  # never the address
