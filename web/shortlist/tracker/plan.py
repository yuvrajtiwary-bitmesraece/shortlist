# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""When each follow-up step is due (spec 3.11). Pure functions: no database, no clock.

Steps run in order: check (day 5), followup1 (day 7), followup2 (day 14), close (day
21), counted in IST calendar days from the day the user applied, so "day 5" is due from
the start of that day and the 10:15 IST daily task picks it up that morning. The user
can change the days in Settings; anything odd falls back to the defaults.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ORDER = ("check", "followup1", "followup2", "close")
DEFAULT_DAYS = {"check": 5, "followup1": 7, "followup2": 14, "close": 21}
MAX_DAY = 60


@dataclass(frozen=True)
class Step:
    action: str
    at: datetime


def days_of(raw: object) -> dict[str, int]:
    """The user's follow-up days, if they're whole days from 1 to 60 that go up in
    order (check < followup1 < followup2 < close); otherwise the defaults."""
    if not isinstance(raw, dict):
        return dict(DEFAULT_DAYS)
    out: dict[str, int] = {}
    for name in ORDER:
        value = raw.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_DAY:
            return dict(DEFAULT_DAYS)
        out[name] = value
    values = [out[name] for name in ORDER]
    if any(a >= b for a, b in pairwise(values)):
        return dict(DEFAULT_DAYS)
    return out


def due(applied_at: datetime, day: int) -> datetime:
    """The start of the IST day `day` days after the day of applying."""
    start = applied_at.astimezone(IST).date() + timedelta(days=day)
    return datetime.combine(start, time(0), tzinfo=IST)


def first(applied_at: datetime, days: dict[str, int]) -> Step:
    return Step(ORDER[0], due(applied_at, days[ORDER[0]]))


def after(action: str, applied_at: datetime, days: dict[str, int]) -> Step | None:
    """The step after `action`, or None when the plan is done."""
    index = ORDER.index(action) + 1
    if index >= len(ORDER):
        return None
    name = ORDER[index]
    return Step(name, due(applied_at, days[name]))


def upcoming(applied_at: datetime, now: datetime, days: dict[str, int]) -> Step | None:
    """The first step still to come at `now`, or None when every day of it has passed."""
    steps = (Step(name, due(applied_at, days[name])) for name in ORDER)
    return next((step for step in steps if step.at > now), None)


def day_number(applied_at: datetime, now: datetime) -> int:
    """Which day of the plan `now` is (the day of applying is day 0)."""
    return (now.astimezone(IST).date() - applied_at.astimezone(IST).date()).days
