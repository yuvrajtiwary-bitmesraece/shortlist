# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The tracker (spec 3.3, 3.11): applications, what happened to each, and in-app
notifications.

An application exists once the user says "I applied". Its plan (`next_action`,
`next_action_at`) is what the daily follow-up task works through: the day-5 check, the
day-7 and day-14 follow-ups, the day-21 close. Nothing here is ever sent to anyone:
follow-ups are drafts the user sends themselves.
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.utils import timezone

from shortlist.common.ids import uuid7
from shortlist.jobs.models import Job
from shortlist.resumes.models import ResumeVersion


class Application(models.Model):
    class Channel(models.TextChoices):
        COLD_APPLY = "cold_apply", "Applied on their site"
        REFERRAL = "referral", "Asked for a referral"
        EMAIL = "email", "Emailed someone"

    class Status(models.TextChoices):
        APPLIED = "applied", "Waiting to hear"
        REPLIED = "replied", "Replied"
        INTERVIEW = "interview", "Interview"
        OFFER = "offer", "Offer"
        REJECTED = "rejected", "Rejected"
        NO_RESPONSE = "no_response", "No response"
        WITHDRAWN = "withdrawn", "Withdrawn"

    class Action(models.TextChoices):
        CHECK = "check", "Ask whether they replied"
        FOLLOWUP1 = "followup1", "Write the first follow-up"
        FOLLOWUP2 = "followup2", "Write the last follow-up"
        CLOSE = "close", "Mark it as no response"

    # A reply, an interview or an offer is a callback (the stats page counts them).
    CALLBACKS = (Status.REPLIED, Status.INTERVIEW, Status.OFFER)

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="applications"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="applications")
    resume_version = models.ForeignKey(
        ResumeVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    applied_at = models.DateTimeField()
    channels = ArrayField(
        models.CharField(max_length=20, choices=Channel.choices), default=list, blank=True
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.APPLIED)
    next_action = models.CharField(max_length=20, choices=Action.choices, blank=True, default="")
    next_action_at = models.DateTimeField(null=True, blank=True)
    callback_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "applications"
        constraints = [
            models.UniqueConstraint(fields=["user", "job"], name="applications_user_job_unique")
        ]
        indexes = [
            models.Index(fields=["user", "-applied_at"], name="applications_user_list"),
            # The daily task: what's due, across everyone.
            models.Index(
                fields=["next_action_at"],
                name="applications_due",
                condition=~models.Q(next_action=""),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.status} {self.id}"

    @property
    def is_open(self) -> bool:
        return self.status == self.Status.APPLIED

    @property
    def has_people(self) -> bool:
        """Someone was emailed or asked for a referral, so a follow-up has a reader."""
        return self.Channel.EMAIL in self.channels or self.Channel.REFERRAL in self.channels


class ApplicationEvent(models.Model):
    class Type(models.TextChoices):
        APPLIED = "applied", "Applied"
        REFERRAL_REQUESTED = "referral_requested", "Sent a connection request"
        REQUEST_ACCEPTED = "request_accepted", "Connection request accepted"
        EMAIL_SENT = "email_sent", "Sent an email"
        FOLLOWUP_SENT = "followup_sent", "Sent a follow-up"
        CHECK_ANSWERED = "check_answered", "Answered “Any reply?”"
        REPLY = "reply", "They replied"
        INTERVIEW = "interview", "Interview"
        OFFER = "offer", "Offer"
        REJECTED = "rejected", "Rejected"
        WITHDRAW_REMINDER = "withdraw_reminder", "Reminder to withdraw pending requests"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=30, choices=Type.choices)
    channel = models.CharField(max_length=20, blank=True)
    # Ids only (a candidate, a contact, a draft) and small answers: never a name or an
    # address.
    data = models.JSONField(default=dict, blank=True)
    # When it happened (an email sent before "I applied" keeps its own time).
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "application_events"
        indexes = [models.Index(fields=["application", "created_at"], name="app_events_timeline")]

    def __str__(self) -> str:
        return f"{self.type} {self.id}"


class Notification(models.Model):
    class Channel(models.TextChoices):
        INAPP = "inapp"
        EARLYBIRD = "earlybird"  # through EarlyBird's Telegram bot (Block 10)

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=30)
    text = models.CharField(max_length=500)
    url = models.CharField(max_length=300)  # a path inside Shortlist
    channel = models.CharField(max_length=20, choices=Channel.choices, default=Channel.INAPP)
    delivered_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "notifications"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="notifications_user"),
            models.Index(
                fields=["user"],
                name="notifications_unread",
                condition=models.Q(read_at__isnull=True),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.id}"


class PushSubscription(models.Model):
    """A browser that turned on notifications (Settings → Reminders). The endpoint is an
    address at that browser's push service; the keys encrypt messages for it alone."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    device = models.CharField(max_length=80, blank=True)  # "Chrome on Android"
    failures = models.PositiveSmallIntegerField(default=0)  # in a row
    last_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "push_subscriptions"

    def __str__(self) -> str:
        return f"{self.device or 'browser'} {self.id}"


class Reminders(models.Model):
    """A user's reminder choice and what their last reminder covered, so the same things
    aren't sent every day (tracker/reminders.py)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE, related_name="+"
    )
    email = models.BooleanField(default=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    last_keys = ArrayField(models.CharField(max_length=80), default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "reminders"

    def __str__(self) -> str:
        return f"reminders {self.user_id}"
