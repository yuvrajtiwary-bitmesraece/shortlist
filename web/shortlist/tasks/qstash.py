# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""QStash: publishing, checking signatures and counting messages (spec 3.13, 7).

Checked against the `qstash` SDK 3.5 source and Upstash's docs (December 2026):
- Every request QStash sends carries `Upstash-Signature`, a JWT signed with the current
  (or, after a rotation, the next) signing key. Its `sub` is the URL QStash was given,
  and its `body` claim is the body's SHA-256. The SDK's `Receiver` checks all of it.
- Each delivery attempt, retries included, is a billed message: the shared free plan has
  1,000 a day, and Shortlist keeps to 250 (QSTASH_DAILY_BUDGET).
- The free plan delays a message by at most 7 days.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import connection, transaction
from django.http import HttpRequest
from django.utils import timezone

from shortlist.common import outside

from .models import QStashDay

if TYPE_CHECKING:
    from qstash import QStash

logger = logging.getLogger(__name__)

MAX_DELAY = timedelta(days=7)  # the free plan's longest delay
RETRIES = 3  # spec 3.13; each retry is another billed message
CLOCK_TOLERANCE_S = 5
SIGNATURE_HEADER = "Upstash-Signature"


def client() -> "QStash":
    """Publishing retries twice, quickly: a web request is waiting."""
    outside.guard("QStash")
    from qstash import QStash  # here: ~60 ms that most cold starts needn't pay

    return QStash(
        settings.QSTASH_TOKEN,
        base_url=settings.QSTASH_URL or None,
        retry={"retries": 2, "backoff": lambda _attempt: 300.0},
    )


def endpoint(path: str) -> str:
    """The full URL QStash calls (and signs) for one of our internal paths."""
    return settings.WEB_BASE_URL + path


def verify(request: HttpRequest) -> bool:
    """True only for a request QStash signed for exactly this URL and body. With no
    signing keys configured nothing passes: internal endpoints fail closed."""
    current = settings.QSTASH_CURRENT_SIGNING_KEY
    upcoming = settings.QSTASH_NEXT_SIGNING_KEY
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if not (current and upcoming and signature):
        return False
    try:
        body = request.body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    from qstash import Receiver
    from qstash.errors import SignatureError

    try:
        Receiver(current, upcoming).verify(
            signature=signature,
            body=body,
            url=endpoint(request.path),
            clock_tolerance=CLOCK_TOLERANCE_S,
        )
    except SignatureError:
        # The route's name, not the path: a path can carry anything someone typed.
        route = request.resolver_match.url_name if request.resolver_match else ""
        logger.warning("qstash signature refused route=%s", route)
        return False
    return True


_COUNT = """
INSERT INTO qstash_usage_daily (day, messages)
VALUES (%s, 1)
ON CONFLICT (day) DO UPDATE SET messages = qstash_usage_daily.messages + 1
RETURNING messages
"""


def count_delivery(now: datetime | None = None) -> int:
    """Count one delivery we received (a billed message) and warn the admins, once a
    day, when today goes past the budget. Returns today's count."""
    when = now or timezone.now()
    day = when.astimezone(UTC).date()
    with connection.cursor() as cursor:
        cursor.execute(_COUNT, [day])
        row = cursor.fetchone()
    messages = int(row[0]) if row else 0
    if messages > settings.QSTASH_DAILY_BUDGET:
        _warn_once(day, messages, when)
    return messages


def _warn_once(day: date, messages: int, now: datetime) -> None:
    from shortlist.tracker import notify  # the tracker owns notifications

    with transaction.atomic():
        claimed = QStashDay.objects.filter(day=day, warned_at__isnull=True).update(warned_at=now)
        if claimed:
            logger.warning(
                "qstash over budget messages=%s budget=%s", messages, settings.QSTASH_DAILY_BUDGET
            )
            notify.admins(
                "qstash_budget",
                f"Background messages today: {messages}, over the daily budget of "
                f"{settings.QSTASH_DAILY_BUDGET}. QStash's free plan (shared with EarlyBird) "
                "stops at 1,000.",
                "/admin/",
            )


def today(now: datetime | None = None) -> int:
    when = now or timezone.now()
    row = QStashDay.objects.filter(day=when.astimezone(UTC).date()).first()
    return row.messages if row else 0
