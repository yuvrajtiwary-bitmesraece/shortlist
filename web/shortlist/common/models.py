# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.conf import settings
from django.db import models


class RateCounter(models.Model):
    """Fixed-window rate-limit counters (spec 7: database counters, no Redis).

    One row per (user, bucket, window). Old windows are deleted by the daily
    maintenance task."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    bucket = models.CharField(max_length=40)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "rate_counters"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "bucket", "window_start"], name="rate_counters_unique_window"
            )
        ]

    def __str__(self) -> str:
        return f"{self.bucket} {self.window_start:%Y-%m-%d %H:%M} {self.count}"


class WorkClaim(models.Model):
    """Who is running a search right now (common/locks.py): one row per piece of work,
    held until `until` or until the work ends. Unlike a lock inside a transaction, it
    keeps no database connection busy while Exa or a company's site answers."""

    key = models.BigIntegerField(primary_key=True)
    until = models.DateTimeField()

    class Meta:
        db_table = "work_claims"

    def __str__(self) -> str:
        return f"{self.key} until {self.until:%Y-%m-%d %H:%M:%S}"
