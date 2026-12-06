"""Saving, reading and removing users' API keys, and counting what they spend.

Only `reveal()` ever decrypts a key, and only to call that provider. Nothing here logs
a key or puts one in an exception message.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from django.db import connection, transaction

from shortlist.common import crypto

from .models import ApiCredential, ProviderUsage, SecurityEvent

# Sanity bounds only: no provider's exact key length is assumed (spec 3.12).
MIN_KEY_CHARS = 8
MAX_KEY_CHARS = 256
_VISIBLE_ASCII = re.compile(r"^[\x21-\x7e]+$")

CREDITS = "credits"


class KeyFormatError(ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def clean_key(raw: str) -> str:
    """Trim the pasted text and run light checks. Raises KeyFormatError."""
    key = (raw or "").strip()
    if not key:
        raise KeyFormatError("Paste your key first.")
    if any(ch.isspace() for ch in key):
        raise KeyFormatError(
            "The key has a space or line break in it. Copy it again with the copy button "
            "on the provider's page."
        )
    if not _VISIBLE_ASCII.match(key):
        raise KeyFormatError("That doesn't look like a key: it has characters keys don't use.")
    if len(key) < MIN_KEY_CHARS:
        raise KeyFormatError("That's too short to be a key. Copy the whole key.")
    if len(key) > MAX_KEY_CHARS:
        raise KeyFormatError("That's too long to be a key. Copy just the key.")
    return key


def get(user: Any, provider: str) -> ApiCredential | None:
    return ApiCredential.objects.filter(user=user, provider=provider).first()


def reveal(credential: ApiCredential) -> str:
    """The key itself, to call the provider with. Never log or show it."""
    return crypto.decrypt(credential.ciphertext)


def save(
    user: Any, provider: str, key: str, *, credits_left: int | None, now: datetime
) -> ApiCredential:
    """Store the user's key for `provider`, replacing any earlier one, after it passed
    the provider's test."""
    with transaction.atomic():
        credential, _ = ApiCredential.objects.update_or_create(
            user=user,
            provider=provider,
            defaults={
                "ciphertext": crypto.encrypt(key),
                "last4": key[-4:],
                "status": ApiCredential.Status.OK,
                "validated_at": now,
                "credits_left": credits_left,
                "credits_checked_at": now if credits_left is not None else None,
            },
        )
        SecurityEvent.objects.create(user=user, type=SecurityEvent.Type.KEY_ADDED)
    return credential


def remove(user: Any, provider: str) -> bool:
    with transaction.atomic():
        deleted, _ = ApiCredential.objects.filter(user=user, provider=provider).delete()
        if deleted:
            SecurityEvent.objects.create(user=user, type=SecurityEvent.Type.KEY_REMOVED)
    return bool(deleted)


def mark(credential: ApiCredential, status: str) -> None:
    ApiCredential.objects.filter(pk=credential.pk).update(status=status)
    credential.status = status


def record_use(credential: ApiCredential, *, credits_left: int | None, now: datetime) -> None:
    """After a call: when it was used and, if the provider said, how many credits are left.
    Credits again (a new month) undo "used up"."""
    fields: dict[str, Any] = {"last_used_at": now}
    if credits_left is not None:
        fields.update(credits_left=credits_left, credits_checked_at=now)
        if credits_left > 0 and credential.status == ApiCredential.Status.QUOTA_EXHAUSTED:
            fields["status"] = ApiCredential.Status.OK
    ApiCredential.objects.filter(pk=credential.pk).update(**fields)
    for name, value in fields.items():
        setattr(credential, name, value)


def period(now: datetime) -> str:
    """The month credits count against, as `YYYY-MM` in UTC."""
    return now.astimezone(UTC).strftime("%Y-%m")


_ADD_USAGE = """
INSERT INTO provider_usage (user_id, provider, period, unit, count)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (user_id, provider, period, unit)
DO UPDATE SET count = provider_usage.count + EXCLUDED.count
"""


def add_usage(user_id: Any, provider: str, count: int, now: datetime, unit: str = CREDITS) -> None:
    if count <= 0:
        return
    with connection.cursor() as cursor:
        cursor.execute(_ADD_USAGE, [user_id, provider, period(now), unit, count])


def used(user_id: Any, provider: str, now: datetime, unit: str = CREDITS) -> int:
    row = (
        ProviderUsage.objects.filter(
            user_id=user_id, provider=provider, period=period(now), unit=unit
        )
        .values_list("count", flat=True)
        .first()
    )
    return int(row or 0)


def credits_left(
    credential: ApiCredential,
    *,
    monthly: int,
    now: datetime,
    spent: Callable[[], int] | None = None,
) -> int:
    """What the provider last reported this month, or else the monthly allowance minus
    what we've spent this month (counted by `spent`, when a provider counts its own way)."""
    checked = credential.credits_checked_at
    if credential.credits_left is not None and checked and period(checked) == period(now):
        return max(0, credential.credits_left)
    count = spent() if spent else used(credential.user_id, credential.provider, now)
    return max(0, monthly - count)
