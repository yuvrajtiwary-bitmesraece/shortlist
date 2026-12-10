# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Free use outlasts a deleted account (security audit finding 4, delta 2026-12-09).

Without this, "Delete everything" and signing in again would hand out new free runs on
Shortlist's Gemini key and a new day of free searches on its Exa key, as often as someone
liked. So deleting an account keeps one small row:

- a fingerprint of the email: HMAC-SHA256 under the server's SECRET_KEY, so it can't be
  turned back into the address, and only the same address signing up again matches it.
  Gmail addresses match the way Google treats them (dots and +tags don't count);
- the free runs left, and today's rate-limit counts.

When that email signs up again, the new account starts from those numbers and the row is
deleted. A row with nothing to carry is never kept, and one that only carried today's
counts goes after two days (tasks/maintenance.py). Admins and the demo keep nothing: they
have no limits. A new SECRET_KEY forgets every row, which only gives runs back.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils.crypto import salted_hmac

from shortlist.common import request_cache
from shortlist.common.models import RateCounter
from shortlist.profiles.models import Profile
from shortlist.runs.models import Run

from .models import FreeUse, User

_SALT = "shortlist.accounts.free_use"
_GMAIL = ("gmail.com", "googlemail.com")
# Rate-limit windows still running: the longest limit is a day.
COUNTERS_KEPT = timedelta(days=1)

Counters = list[list[object]]  # [[bucket, window start (ISO 8601), count], ...]


def canonical(email: str) -> str:
    """The address as its mail provider tells people apart: for Gmail, "A.Sha+x@gmail.com"
    and "asha@googlemail.com" are the same inbox."""
    local, _, domain = email.strip().lower().rpartition("@")
    if domain in _GMAIL:
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def fingerprint(email: str) -> str:
    return salted_hmac(_SALT, canonical(email), algorithm="sha256").hexdigest()


def _merge(earlier: Counters, now: Counters) -> Counters:
    """The higher count for each (bucket, window)."""
    counts: dict[tuple[str, str], int] = {}
    for bucket, start, count in [*earlier, *now]:
        key = (str(bucket), str(start))
        counts[key] = max(counts.get(key, 0), int(str(count)))
    return [[bucket, start, count] for (bucket, start), count in sorted(counts.items())]


def remember(user: User, now: datetime) -> None:
    """Keep what `user` used of the free tier. Call inside the transaction that deletes
    them, before the delete."""
    profile = Profile.objects.filter(user=user).only("trial_runs_left", "is_demo").first()
    if user.is_staff or (profile is not None and profile.is_demo):
        return
    full = int(settings.TRIAL_RUNS_PER_USER)
    left = full
    if profile is not None:
        # A free run held by a run without its fit report goes back, as when one job is
        # deleted: the report is what a free run pays for.
        held = Run.objects.filter(user=user, trial_reserved=True, fit_report__isnull=True)
        left = profile.trial_runs_left + held.count()
    counters: Counters = [
        [row.bucket, row.window_start.isoformat(), row.count]
        for row in RateCounter.objects.filter(
            user=user, window_start__gt=now - COUNTERS_KEPT, count__gt=0
        ).order_by("bucket", "window_start")
    ]
    key = fingerprint(user.email)
    earlier = FreeUse.objects.select_for_update().filter(email_hash=key).first()
    if earlier is not None:
        left = min(left, earlier.trial_runs_left)
        counters = _merge(earlier.counters, counters)
    left = max(0, min(left, full))
    if left == full and not counters:
        return  # nothing used: nothing to keep
    FreeUse.objects.update_or_create(
        email_hash=key, defaults={"trial_runs_left": left, "counters": counters}
    )


def claim(user: User) -> None:
    """A new account for an email deleted before starts where that one left off."""
    with transaction.atomic():
        row = FreeUse.objects.select_for_update().filter(email_hash=fingerprint(user.email)).first()
        if row is None:
            return
        Profile.objects.update_or_create(
            user=user, defaults={"trial_runs_left": row.trial_runs_left}
        )
        RateCounter.objects.bulk_create(
            [
                RateCounter(
                    user=user,
                    bucket=str(bucket),
                    window_start=datetime.fromisoformat(str(start)),
                    count=int(str(count)),
                )
                for bucket, start, count in row.counters
            ],
            ignore_conflicts=True,
        )
        row.delete()
    request_cache.forget(("profile", user.pk))
