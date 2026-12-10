# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Saving, reading and removing users' API keys.

Only `reveal()` ever decrypts a key, and only to call that provider. Nothing here logs
a key or puts one in an exception message.
"""

import re
from datetime import datetime
from typing import Any

from django.db import transaction

from shortlist.common import crypto, request_cache

from .models import ApiCredential, SecurityEvent

# Sanity bounds only: no provider's exact key length is assumed (spec 3.12).
MIN_KEY_CHARS = 8
MAX_KEY_CHARS = 256
_VISIBLE_ASCII = re.compile(r"^[\x21-\x7e]+$")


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


def _cached(user: Any, provider: str) -> tuple[str, Any, str]:
    return ("key", user.pk, provider)


def get(user: Any, provider: str) -> ApiCredential | None:
    """The user's key row for `provider`, read once per request: the job page's trial
    line and its people and HR cards each asked for it. Everything below that changes
    the row forgets it."""
    return request_cache.get_or_make(
        _cached(user, provider),
        lambda: ApiCredential.objects.filter(user=user, provider=provider).first(),
    )


def reveal(credential: ApiCredential) -> str:
    """The key itself, to call the provider with. Never log or show it."""
    return crypto.decrypt(credential.ciphertext)


def save(user: Any, provider: str, key: str, *, now: datetime) -> ApiCredential:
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
                "credits_left": None,
                "credits_checked_at": None,
            },
        )
        SecurityEvent.objects.create(user=user, type=SecurityEvent.Type.KEY_ADDED)
    request_cache.forget(_cached(user, provider))
    return credential


def remove(user: Any, provider: str) -> bool:
    with transaction.atomic():
        deleted, _ = ApiCredential.objects.filter(user=user, provider=provider).delete()
        if deleted:
            SecurityEvent.objects.create(user=user, type=SecurityEvent.Type.KEY_REMOVED)
    request_cache.forget(_cached(user, provider))
    return bool(deleted)


def mark(credential: ApiCredential, status: str) -> None:
    ApiCredential.objects.filter(pk=credential.pk).update(status=status)
    credential.status = status
    request_cache.forget(("key", credential.user_id, credential.provider))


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
    request_cache.forget(("key", credential.user_id, credential.provider))
