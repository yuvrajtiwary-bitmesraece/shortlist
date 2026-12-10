# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Per-user rate limits backed by one atomic UPSERT (spec 7).

`hit()` counts an attempt and says whether it's allowed. The UPSERT makes concurrent
requests safe: two uploads at the same moment can't both see "9 used". Admins
(ADMIN_EMAILS) are neither counted nor limited: they test the app many times a day.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from django.db import connection

from . import request_cache

if TYPE_CHECKING:
    from shortlist.accounts.models import User


@dataclass(frozen=True)
class Limit:
    bucket: str
    max_hits: int
    window: timedelta


RESUME_UPLOADS = Limit("resume_upload", 10, timedelta(days=1))
JOB_ADDS = Limit("job_add", 30, timedelta(minutes=1))  # "expensive endpoints": URL fetches
# Pages fetched from links the user gives, per day: a cap on how much of the web one
# account can make Shortlist's servers fetch (security audit, 2026-12-09).
JOB_LINKS = Limit("job_link", 100, timedelta(days=1))
# GitHub imports: unsigned GitHub calls share the server's 60 an hour, so one account
# importing over and over would block everyone's imports.
GITHUB_IMPORTS = Limit("github_import", 10, timedelta(days=1))
JOB_PARSES = Limit("job_parse", 10, timedelta(days=1))  # parses on the app key (spec 3.5)
APPLICATION_ANSWERS = Limit("answers", 10, timedelta(days=1))  # app key, ≤ 5 questions each
KEY_VALIDATIONS = Limit("key_validation", 10, timedelta(hours=1))  # spec 7
# An "expensive endpoint" (spec 7). Credits are capped separately: ≤ 5 per search.
REFERRER_SEARCHES = Limit("referrer_search", 30, timedelta(minutes=1))
# People searches on Shortlist's own Exa key: a daily share of the monthly budget.
EXA_PEOPLE = Limit("referrer_exa", 5, timedelta(days=1))
# Work email lookups (public sources, delta 2026-12-08): "expensive" (spec 7), and a
# few a day, as the first look at a company spends a little of the Exa budget.
EMAIL_LOOKUPS = Limit("email_lookup", 30, timedelta(minutes=1))
EMAIL_SEARCHES = Limit("email_search", 10, timedelta(days=1))
# Web searches for one person's address (about $0.012 each on Shortlist's Exa key).
EMAIL_PEOPLE = Limit("email_person", 20, timedelta(days=1))
# "Send a test" for reminders (a notification or an email to yourself).
REMINDER_TESTS = Limit("reminder_test", 5, timedelta(days=1))

_UPSERT = """
INSERT INTO rate_counters (user_id, bucket, window_start, count)
VALUES (%s, %s, %s, 1)
ON CONFLICT (user_id, bucket, window_start)
DO UPDATE SET count = rate_counters.count + 1
RETURNING count
"""


def window_start(limit: Limit, now: datetime | None = None) -> datetime:
    """Windows are aligned to the Unix epoch (a 1-day window starts at 00:00 UTC)."""
    now = now or datetime.now(UTC)
    seconds = int(limit.window.total_seconds())
    return datetime.fromtimestamp(int(now.timestamp()) // seconds * seconds, UTC)


def hit(user: "User", limit: Limit, now: datetime | None = None) -> bool:
    """Count one attempt. False when this attempt goes over the limit."""
    if user.is_staff:
        return True
    start = window_start(limit, now)
    with connection.cursor() as cursor:
        cursor.execute(_UPSERT, [user.pk, limit.bucket, start])
        (count,) = cursor.fetchone()
    request_cache.forget(_cached(user, limit, start))
    return int(count) <= limit.max_hits


_USED = """
SELECT count FROM rate_counters WHERE user_id = %s AND bucket = %s AND window_start = %s
"""


def left(user: "User", limit: Limit, now: datetime | None = None) -> int | None:
    """Attempts left in the current window; None for admins (no limit). Read once per
    request (the HR and people cards both show it); hit and refund forget it."""
    if user.is_staff:
        return None
    start = window_start(limit, now)

    def read() -> int:
        with connection.cursor() as cursor:
            cursor.execute(_USED, [user.pk, limit.bucket, start])
            row = cursor.fetchone()
        return max(0, limit.max_hits - (int(row[0]) if row else 0))

    return request_cache.get_or_make(_cached(user, limit, start), read)


def _cached(user: "User", limit: Limit, start: datetime) -> tuple[str, object, str, datetime]:
    return ("ratelimit", user.pk, limit.bucket, start)


_REFUND = """
UPDATE rate_counters SET count = count - 1
WHERE user_id = %s AND bucket = %s AND window_start = %s AND count > 0
"""


def refund(user: "User", limit: Limit, now: datetime | None = None) -> None:
    """Give back an attempt that didn't happen (the call it was counted for failed).
    Pass the same `now` as the hit so both land in the same window."""
    if user.is_staff:
        return  # never counted
    start = window_start(limit, now)
    request_cache.forget(_cached(user, limit, start))
    with connection.cursor() as cursor:
        cursor.execute(_REFUND, [user.pk, limit.bucket, start])
