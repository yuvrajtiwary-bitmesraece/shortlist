"""Per-user rate limits backed by one atomic UPSERT (spec 7).

`hit()` counts an attempt and says whether it's allowed. The UPSERT makes concurrent
requests safe: two uploads at the same moment can't both see "9 used".
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import connection


@dataclass(frozen=True)
class Limit:
    bucket: str
    max_hits: int
    window: timedelta


RESUME_UPLOADS = Limit("resume_upload", 10, timedelta(days=1))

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


def hit(user_id: Any, limit: Limit, now: datetime | None = None) -> bool:
    """Count one attempt. False when this attempt goes over the limit."""
    with connection.cursor() as cursor:
        cursor.execute(_UPSERT, [user_id, limit.bucket, window_start(limit, now)])
        (count,) = cursor.fetchone()
    return int(count) <= limit.max_hits
