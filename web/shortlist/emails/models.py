"""Work emails found for the user (spec 3.3, 3.10, delta 2026-12-08).

Only what the card shows: the address, the person's name and position (so the email
greets them), where the address was seen or why it's likely, and, for addresses Hunter
found before Shortlist stopped using it, Hunter's confidence and verification. Stored
only after the user clicks, per (user, job); deleted after 30 days unless the user
applied to that job (tasks/maintenance.py).

`CompanyMail` keeps what the public sources said about a company's domain for 7 days, so
the next person asking about the same company costs nothing.
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job
from shortlist.referrers.models import ReferrerCandidate


class EmailContact(models.Model):
    class Source(models.TextChoices):
        PUBLIC = "public"  # published: the company's site, a web page, a commit
        LIKELY = "likely"  # the company's pattern applied to the person's name
        INBOX = "inbox"  # a hiring or general inbox the company publishes
        FINDER = "hunter_finder"  # Hunter's "Find email" (no longer offered)
        DOMAIN = "hunter_domain"  # Hunter's "Find HR emails" (no longer offered)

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
    # 0-100: for a likely address, the share of public ones that fit the pattern
    confidence = models.PositiveSmallIntegerField(null=True, blank=True)
    source = models.CharField(max_length=20, choices=Source.choices)
    found_at = models.URLField(max_length=500, blank=True)  # the page or repository
    basis = models.CharField(max_length=200, blank=True)  # why a likely address is likely
    verification = models.CharField(
        max_length=10, choices=Verification.choices, default=Verification.UNKNOWN
    )
    # What the company's mail server said when the user pressed Check (Reoon's status
    # word: safe, invalid, catch_all...), and when (delta 2026-12-08).
    checked = models.CharField(max_length=20, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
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


class CompanyMail(models.Model):
    """What the public sources said about one company's email domain, for 7 days:
    whether it takes email, and the addresses seen (and where). Public data only;
    deleted after 30 days."""

    domain = models.CharField(max_length=200, unique=True)
    company_key = models.CharField(max_length=200, db_index=True)  # "razorpay"
    mx = models.BooleanField(null=True)
    seen = models.JSONField(default=list, blank=True)  # [{"email", "name", "where"}]
    counts = models.JSONField(default=dict, blank=True)  # per source, for /status
    checked_at = models.DateTimeField()
    # What its mail server said through Reoon (delta 2026-12-08): it accepts every
    # address, so a check can't tell; and the form it accepted for someone ("first.last"),
    # or "none" when none of the forms tried existed.
    catch_all = models.BooleanField(default=False)
    server_form = models.CharField(max_length=20, blank=True)

    class Meta:
        db_table = "company_mail"

    def __str__(self) -> str:
        return self.domain
