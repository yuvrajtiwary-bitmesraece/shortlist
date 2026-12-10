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
