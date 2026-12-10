# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Linking a Shortlist account to EarlyBird (spec 3.14, Linking accounts).

Settings → "Connect EarlyBird" makes an 8-character code that works once, for 10
minutes, and a Telegram deep link to EarlyBird's bot with it. The bot calls
POST /internal/earlybird/link (HMAC) with the code and the EarlyBird user id. One
EarlyBird account belongs to one Shortlist account: linking it again from another
Shortlist account moves it there.
"""

import secrets
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.db import IntegrityError, transaction

from .models import EarlyBirdLink, LinkCode

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to misread
LENGTH = 8
VALID_FOR = timedelta(minutes=10)


class LinkRefused(Exception):
    """Unknown, used or expired code."""


def available() -> bool:
    return bool(settings.EARLYBIRD_ENABLED and settings.EARLYBIRD_BOT_USERNAME)


def new_code(user: Any, now: datetime) -> LinkCode:
    LinkCode.objects.filter(user=user, used_at__isnull=True).delete()
    for _ in range(5):
        code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        try:
            with transaction.atomic():
                return LinkCode.objects.create(code=code, user=user, expires_at=now + VALID_FOR)
        except IntegrityError:
            continue  # taken: about 1 in 10^12, try another
    raise RuntimeError("couldn't make a link code")


def live_code(user: Any, now: datetime) -> LinkCode | None:
    return (
        LinkCode.objects.filter(user=user, used_at__isnull=True, expires_at__gt=now)
        .order_by("-expires_at")
        .first()
    )


def deep_link(code: str) -> str:
    bot = quote(settings.EARLYBIRD_BOT_USERNAME, safe="_")
    return f"https://t.me/{bot}?start=link_{code}"


def redeem(code: str, earlybird_user_id: int, now: datetime) -> EarlyBirdLink:
    code = code.strip().upper()
    with transaction.atomic():
        row = LinkCode.objects.select_for_update().filter(code=code).first()
        if row is None or row.used_at is not None or row.expires_at <= now:
            raise LinkRefused
        row.used_at = now
        row.save(update_fields=["used_at"])
        EarlyBirdLink.objects.filter(earlybird_user_id=earlybird_user_id).exclude(
            user_id=row.user_id
        ).delete()
        link, _ = EarlyBirdLink.objects.update_or_create(
            user_id=row.user_id,
            defaults={"earlybird_user_id": earlybird_user_id, "linked_at": now},
        )
    return link


def unlink(user: Any) -> bool:
    LinkCode.objects.filter(user=user, used_at__isnull=True).delete()
    return EarlyBirdLink.objects.filter(user=user).delete()[0] > 0
