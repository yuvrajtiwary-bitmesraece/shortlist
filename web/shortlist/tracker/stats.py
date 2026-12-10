# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The stats page (spec 3.11): applications and callbacks per channel, the callback rate,
and the median days to a first reply. One query; the counting happens here.

An application counts under every channel it used. A callback is a reply, an interview
or an offer. Under 20 applications a channel's rate is marked a small sample.
"""

import statistics
from dataclasses import dataclass

from shortlist.accounts.models import User

from .models import Application

SMALL_SAMPLE = 20
ALL = "all"


@dataclass(frozen=True)
class Row:
    key: str
    label: str
    applications: int
    callbacks: int

    @property
    def rate(self) -> float | None:
        return self.callbacks / self.applications if self.applications else None

    @property
    def percent(self) -> int | None:
        return None if self.rate is None else round(self.rate * 100)

    @property
    def small_sample(self) -> bool:
        return self.applications < SMALL_SAMPLE


@dataclass(frozen=True)
class Stats:
    rows: list[Row]
    total: Row
    median_days_to_reply: float | None
    replies: int


def is_callback(status: str, callback_at: object) -> bool:
    return status in Application.CALLBACKS or callback_at is not None


def compute(user: User) -> Stats:
    apps = list(
        Application.objects.filter(user=user).values_list(
            "channels", "status", "applied_at", "callback_at"
        )
    )
    rows = []
    for key, label in Application.Channel.choices:
        used = [a for a in apps if key in (a[0] or [])]
        rows.append(Row(key, label, len(used), sum(is_callback(a[1], a[3]) for a in used)))
    total = Row(ALL, "All applications", len(apps), sum(is_callback(a[1], a[3]) for a in apps))
    waits = [
        (callback_at - applied_at).total_seconds() / 86400
        for _, _, applied_at, callback_at in apps
        if callback_at is not None and callback_at >= applied_at
    ]
    median = round(statistics.median(waits), 1) if waits else None
    return Stats(rows=rows, total=total, median_days_to_reply=median, replies=len(waits))
