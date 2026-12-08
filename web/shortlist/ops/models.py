from django.db import models


class ProviderErrorDay(models.Model):
    """Failed PDL and Exa calls (Hunter's too, before 2026-12-08) per UTC day and kind,
    for /status (spec 3.18). Counts only: no user, no request, no key."""

    day = models.DateField()
    provider = models.CharField(max_length=20)
    kind = models.CharField(max_length=30)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "provider_errors_daily"
        constraints = [
            models.UniqueConstraint(
                fields=["day", "provider", "kind"], name="provider_errors_daily_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.day} {self.provider} {self.kind}={self.count}"
