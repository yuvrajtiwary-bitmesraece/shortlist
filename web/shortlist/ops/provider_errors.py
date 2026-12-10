# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Counting failed Exa calls for /status (spec 3.18)."""

import logging

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import ProviderErrorDay

logger = logging.getLogger(__name__)


def record(provider: str, kind: str) -> None:
    """Adds one to today's count. Never raises: a count must not break the request."""
    day = timezone.now().date()
    try:
        with transaction.atomic():
            row, created = ProviderErrorDay.objects.get_or_create(
                day=day, provider=provider, kind=kind[:30], defaults={"count": 1}
            )
            if not created:
                ProviderErrorDay.objects.filter(pk=row.pk).update(count=F("count") + 1)
    except Exception:  # a database error, or none to use (a unit test, a worker)
        logger.warning("couldn't count a provider error provider=%s kind=%s", provider, kind)
