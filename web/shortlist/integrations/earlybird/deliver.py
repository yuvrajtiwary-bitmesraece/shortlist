# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Shortlist's notifications through EarlyBird's Telegram bot (spec 3.14).

POST {EARLYBIRD_BASE_URL}/internal/shortlist/notify, HMAC-signed, with
`{notificationId, earlybirdUserId, text, buttonText, buttonUrl}`: plain text up to 500
characters (EarlyBird escapes it) and a button back into Shortlist. Up to 3 retries
with backoff. A 404 means EarlyBird no longer knows the user (blocked the bot, deleted
their account): the link goes and notifications stay in the app. If EarlyBird doesn't
answer at all, this process stops trying for 5 minutes, so a batch of follow-ups isn't
held up by it.
"""

import json
import logging
import time
from collections.abc import Callable

from django.conf import settings

from shortlist.common import outside
from shortlist.tracker.models import Notification

from . import signing
from .models import EarlyBirdLink

logger = logging.getLogger(__name__)

PATH = "/internal/shortlist/notify"
BACKOFF_S = (1.0, 2.0, 4.0)  # 3 retries
TIMEOUT_S = 5.0
PAUSE_S = 300.0
BUTTON = "Open in Shortlist"

_paused_until = 0.0


def configured() -> bool:
    return bool(
        settings.EARLYBIRD_ENABLED
        and settings.EARLYBIRD_BASE_URL
        and settings.EARLYBIRD_SHARED_SECRET
    )


def body_for(notification: Notification, earlybird_user_id: int) -> bytes:
    data: dict[str, object] = {
        "notificationId": str(notification.pk),
        "earlybirdUserId": earlybird_user_id,
        "text": notification.text[:500],
    }
    if notification.url:
        data["buttonText"] = BUTTON
        data["buttonUrl"] = settings.WEB_BASE_URL + notification.url
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def deliver(
    notification: Notification,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> str:
    """Send one notification through the bot if the user linked EarlyBird. Returns what
    happened: off, not_linked, paused, sent, unlinked, refused or failed."""
    import httpx

    outside.guard("EarlyBird")
    global _paused_until
    if not configured():
        return "off"
    link = EarlyBirdLink.objects.filter(user_id=notification.user_id).first()
    if link is None:
        return "not_linked"
    if time.monotonic() < _paused_until:
        return "paused"
    body = body_for(notification, link.earlybird_user_id)
    url = settings.EARLYBIRD_BASE_URL + PATH
    with httpx.Client(timeout=TIMEOUT_S) as client:
        for attempt in range(len(BACKOFF_S) + 1):
            if attempt:
                sleep(BACKOFF_S[attempt - 1])
            headers = {
                "Content-Type": "application/json",
                signing.HEADER: signing.sign(body, settings.EARLYBIRD_SHARED_SECRET, int(clock())),
            }
            try:
                response = client.post(url, content=body, headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("earlybird notify error=%s attempt=%s", type(exc).__name__, attempt)
                continue
            if response.is_success:
                Notification.objects.filter(pk=notification.pk).update(
                    channel=Notification.Channel.EARLYBIRD
                )
                return "sent"
            if response.status_code == 404:
                EarlyBirdLink.objects.filter(pk=link.pk).delete()
                logger.info("earlybird notify 404: unlinked user_id=%s", notification.user_id)
                return "unlinked"
            if response.status_code < 500 and response.status_code not in (408, 429):
                logger.warning("earlybird notify refused status=%s", response.status_code)
                return "refused"
            logger.warning("earlybird notify status=%s attempt=%s", response.status_code, attempt)
    _paused_until = time.monotonic() + PAUSE_S
    return "failed"


def reset_pause() -> None:
    """For tests."""
    global _paused_until
    _paused_until = 0.0
