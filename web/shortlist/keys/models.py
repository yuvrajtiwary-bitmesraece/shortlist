# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Users' own API keys and the security log (spec 3.3, 3.12).

A key is stored only encrypted (MultiFernet over FIELD_ENCRYPTION_KEYS), with its last
4 characters for display. It's decrypted only to call that provider. It's never
logged, never sent to the browser and never sent to the LLM; `__str__` never shows it.
"""

from django.conf import settings
from django.db import models

from shortlist.common.ids import uuid7


class ApiCredential(models.Model):
    class Provider(models.TextChoices):
        GEMINI = "gemini", "Gemini"
        # Used once the user's free daily share of Shortlist's key runs out (delta 2026-12-08)
        EXA = "exa", "Exa"

    class Status(models.TextChoices):
        OK = "ok"
        INVALID = "invalid"
        QUOTA_EXHAUSTED = "quota_exhausted"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_credentials"
    )
    provider = models.CharField(max_length=20, choices=Provider.choices)
    ciphertext = models.TextField()  # Fernet token, never plaintext
    last4 = models.CharField(max_length=4)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OK)
    validated_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    # 0, and when, once the provider said the key's credit is used up: it's tried again
    # when the credit comes back (keys/own.py). Null otherwise.
    credits_left = models.IntegerField(null=True, blank=True)
    credits_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "api_credentials"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "provider"], name="api_credentials_user_provider"
            )
        ]

    def __str__(self) -> str:
        return f"{self.provider} key …{self.last4}"


class SecurityEvent(models.Model):
    class Type(models.TextChoices):
        KEY_ADDED = "key_added"
        KEY_REMOVED = "key_removed"
        EXPORT = "export"
        DELETE_ALL = "delete_all"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="security_events"
    )
    type = models.CharField(max_length=20, choices=Type.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "security_events"
        indexes = [models.Index(fields=["user", "-created_at"], name="security_events_user")]

    def __str__(self) -> str:
        return f"{self.type} {self.created_at:%Y-%m-%d %H:%M}"
