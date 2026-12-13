# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Encryption at rest for small secrets: phone numbers now, users' API keys later.

MultiFernet over FIELD_ENCRYPTION_KEYS (comma-separated). The first key encrypts and
every key can decrypt, so keys rotate without downtime: put a new key first,
re-encrypt with `rotate()`, then drop the old key.
"""

from functools import lru_cache
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

# cryptography (~50 ms to import) is loaded by the first secret, not by every new
# instance: the profile models import this module.
if TYPE_CHECKING:
    from cryptography.fernet import MultiFernet

__all__ = ["decrypt", "encrypt", "rotate"]


@lru_cache(maxsize=4)
def _fernet(keys: str) -> "MultiFernet":
    from cryptography.fernet import Fernet, MultiFernet

    parts = [key.strip() for key in keys.split(",") if key.strip()]
    if not parts:
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS is not set.")
    return MultiFernet([Fernet(key) for key in parts])


def encrypt(plaintext: str) -> str:
    return _fernet(settings.FIELD_ENCRYPTION_KEYS).encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet(settings.FIELD_ENCRYPTION_KEYS).decrypt(token.encode()).decode()


def rotate(token: str) -> str:
    """Re-encrypt with the current first key (for key rotation)."""
    return _fernet(settings.FIELD_ENCRYPTION_KEYS).rotate(token.encode()).decode()
