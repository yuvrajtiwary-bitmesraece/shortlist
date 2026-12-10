# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Field decryption, shared with web (spec 7): MultiFernet over FIELD_ENCRYPTION_KEYS.

The AI service only decrypts, and only for the PDF header (the phone number). The
value never goes to a model or a log.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from .settings import Settings


def decrypt(settings: Settings, token: str) -> str:
    """The plaintext, or "" if there's nothing to decrypt or no key can read it."""
    if not token or settings.field_encryption_keys is None:
        return ""
    keys = [k.strip() for k in settings.field_encryption_keys.get_secret_value().split(",")]
    try:
        fernet = MultiFernet([Fernet(k) for k in keys if k])
        return fernet.decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""
