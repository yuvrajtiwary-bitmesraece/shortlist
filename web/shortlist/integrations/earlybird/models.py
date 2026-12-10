# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird tables (spec 3.3, 3.14).

- earlybird_links: one EarlyBird (Telegram) account per Shortlist user, and back.
- link_codes: the 8-character codes the bot redeems, valid 10 minutes, used once.
- processed_events: the Kafka events already applied (idempotency), kept 7 days.
- pending_alerts: alerts that arrived before their job; retried each tick, dropped after
  24 hours.
- dead_letters: events that can't be read (poison), kept for a look, 30 days.
- earlybird_auto_prepares: the background runs auto-prepare started (at most 3 per user
  per day), and whether the user was told how each went.
- earlybird_consumer_state: one row: the consumer's lease (one tick at a time) and its
  failures in a row (the admins hear after 3).
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7


class EarlyBirdLink(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="earlybird_link",
    )
    earlybird_user_id = models.BigIntegerField(unique=True)  # EarlyBird's user id (a long)
    linked_at = models.DateTimeField()

    class Meta:
        db_table = "earlybird_links"

    def __str__(self) -> str:
        return f"{self.user_id} ↔ {self.earlybird_user_id}"


class LinkCode(models.Model):
    code = models.CharField(max_length=8, primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="earlybird_codes"
    )
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "link_codes"

    def __str__(self) -> str:
        return f"code for {self.user_id}"


class ProcessedEvent(models.Model):
    pk = models.CompositePrimaryKey("event_id", "consumer")
    event_id = models.CharField(max_length=64)
    consumer = models.CharField(max_length=40)
    processed_at = models.DateTimeField()

    class Meta:
        db_table = "processed_events"

    def __str__(self) -> str:
        return f"{self.consumer} {self.event_id}"


class PendingAlert(models.Model):
    eb_alert_id = models.CharField(max_length=100, primary_key=True)
    earlybird_user_id = models.BigIntegerField()
    eb_posting_id = models.CharField(max_length=100)
    score = models.SmallIntegerField()
    received_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "pending_alerts"
        indexes = [models.Index(fields=["eb_posting_id"], name="pending_alerts_posting")]

    def __str__(self) -> str:
        return self.eb_alert_id


class DeadLetter(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    topic = models.CharField(max_length=200)
    partition = models.IntegerField()
    offset = models.BigIntegerField()
    error = models.CharField(max_length=500)
    payload = models.TextField()  # base64 of the raw message (the first 32 KB)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "dead_letters"

    def __str__(self) -> str:
        return f"{self.topic}[{self.partition}]@{self.offset}"


class AutoPrepare(models.Model):
    run = models.OneToOneField(
        "runs.Run", primary_key=True, on_delete=models.CASCADE, related_name="auto_prepare"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "earlybird_auto_prepares"
        indexes = [models.Index(fields=["user", "-created_at"], name="auto_prepares_user")]

    def __str__(self) -> str:
        return f"auto-prepare {self.run_id}"


class ConsumerState(models.Model):
    NAME = "earlybird"

    name = models.CharField(max_length=40, primary_key=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    failures = models.PositiveIntegerField(default=0)  # in a row
    last_ok_at = models.DateTimeField(null=True, blank=True)
    # Messages still waiting in Kafka after the last good tick (None: unknown).
    lag = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    alerted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "earlybird_consumer_state"

    def __str__(self) -> str:
        return self.name
