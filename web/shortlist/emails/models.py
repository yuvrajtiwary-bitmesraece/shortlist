"""Work emails found for the user (spec 3.3, 3.10, delta 2026-12-08).

Only what the card shows: the address, the person's name and position (so the email
greets them), where the address was seen or why it's likely, and, for addresses Hunter
found before Shortlist stopped using it, Hunter's confidence and verification. Stored
only after the user clicks, per (user, job); deleted after 30 days unless the user
applied to that job (tasks/maintenance.py).

`CompanyMail` keeps what the public sources said about a company's domain for 7 days, so
the next person asking about the same company costs nothing.

`MailForm` counts, per domain, which forms of address went through and which bounced
when Shortlist users sent to them (delta 2026-12-08): one email that goes through
tells everyone how that company's addresses look. Forms and counts only: no address,
no name, no user.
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
        GUESS = "guess"  # a common form, on request, when nothing shows the pattern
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
    # The form a likely or guessed address was made with ("first.last"), so what happens
    # to it teaches Shortlist about the company's addresses.
    form = models.CharField(max_length=20, blank=True)

    class Outcome(models.TextChoices):
        NONE = "", "Not told"
        WENT = "went", "Went through"
        BOUNCED = "bounced", "Bounced"

    # What the user saw after sending: Gmail's "Address not found", or nothing.
    outcome = models.CharField(max_length=10, choices=Outcome.choices, default="", blank=True)
    outcome_at = models.DateTimeField(null=True, blank=True)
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
    provider = models.CharField(max_length=20, blank=True)  # "google", "microsoft", "zoho"
    seen = models.JSONField(default=list, blank=True)  # [{"email", "name", "where"}]
    counts = models.JSONField(default=dict, blank=True)  # per source, for /status
    checked_at = models.DateTimeField()

    class Meta:
        db_table = "company_mail"

    def __str__(self) -> str:
        return self.domain


class MailForm(models.Model):
    """One form of address at one domain ("first.last" at razorpay.com): whether the
    company's public addresses show it, and how many emails sent to addresses in that
    form went through or bounced, as Shortlist users told us. No address, name or user:
    kept a year after the last change."""

    domain = models.CharField(max_length=200)
    form = models.CharField(max_length=20)
    public = models.BooleanField(default=False)  # the public addresses show this pattern
    went = models.PositiveIntegerField(default=0)
    bounced = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField()

    class Meta:
        db_table = "mail_forms"
        constraints = [models.UniqueConstraint(fields=["domain", "form"], name="mail_forms_unique")]

    def __str__(self) -> str:
        return f"{self.domain} {self.form}"
