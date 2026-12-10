# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Gemini's free daily limits reset at midnight Pacific time (spec 2, 3.12); Shortlist
shows that moment in IST. America/Los_Angeles moves between UTC-8 and UTC-7, so the
reset is 1:30 pm IST in winter and 12:30 pm IST during US daylight time.

The AI service has the same rules (`shortlist_ai/quota.py`): it enforces them, and web
only shows them.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
IST = ZoneInfo("Asia/Kolkata")


def today(now: datetime) -> date:
    """The Pacific date Gemini's daily counters are on."""
    return now.astimezone(PACIFIC).date()


def reset_at(now: datetime) -> datetime:
    """The next Pacific midnight: when today's free requests come back."""
    return datetime.combine(today(now) + timedelta(days=1), time(0), tzinfo=PACIFIC)


def reset_label(now: datetime) -> str:
    """ "1:30 pm IST", or "1:30 pm IST tomorrow" when that's after midnight in India."""
    at = reset_at(now).astimezone(IST)
    hour = at.hour % 12 or 12
    text = f"{hour}:{at:%M} {'am' if at.hour < 12 else 'pm'} IST"
    if at.date() != now.astimezone(IST).date():
        text += " tomorrow"
    return text
