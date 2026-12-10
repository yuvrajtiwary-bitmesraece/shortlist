# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Re-encrypt every stored secret with the first key in FIELD_ENCRYPTION_KEYS (spec 3.12).

Rotation: put the new key first in FIELD_ENCRYPTION_KEYS (keep the old one after it)
in both services, deploy, run this, then remove the old key. Safe to run twice.
"""

from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from shortlist.common import crypto
from shortlist.keys.models import ApiCredential
from shortlist.profiles.models import Profile


class Command(BaseCommand):
    help = "Re-encrypt users' API keys and phone numbers with the current first key."

    def handle(self, *args: Any, **options: Any) -> None:
        keys = phones = 0
        with transaction.atomic():
            for pk, token in ApiCredential.objects.values_list("pk", "ciphertext").iterator():
                ApiCredential.objects.filter(pk=pk).update(ciphertext=crypto.rotate(token))
                keys += 1
            rows = Profile.objects.exclude(phone_enc="").values_list("pk", "phone_enc")
            for pk, token in rows.iterator():
                Profile.objects.filter(pk=pk).update(phone_enc=crypto.rotate(token))
                phones += 1
        self.stdout.write(f"Re-encrypted {keys} API keys and {phones} phone numbers.")
