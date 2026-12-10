# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Shortlist's QStash schedules (spec 3.13), created by `manage.py setup_schedules`.

Times are IST through QStash's `CRON_TZ=` prefix. The free plan allows 10 active
schedules per account; EarlyBird uses 3 of them. The EarlyBird consumer's schedule is
only created while EARLYBIRD_ENABLED is on (96 messages a day otherwise wasted), and
isn't retried: the next tick is 15 minutes away anyway.
"""

from dataclasses import dataclass

from django.conf import settings

TZ = "CRON_TZ=Asia/Kolkata"
ID_PREFIX = "shortlist-"  # the QStash account is shared with EarlyBird


@dataclass(frozen=True)
class Schedule:
    name: str
    cron: str
    task_path: str
    about: str
    retries: int = 3  # spec 3.13; each retry is a billed message
    needs: str = ""  # a setting that must be on for the schedule to exist

    @property
    def wanted(self) -> bool:
        return not self.needs or bool(getattr(settings, self.needs, False))

    @property
    def schedule_id(self) -> str:
        return ID_PREFIX + self.name.replace("_", "-")

    @property
    def path(self) -> str:
        return f"/internal/schedules/{self.name}"


SCHEDULES: dict[str, Schedule] = {
    s.name: s
    for s in (
        Schedule(
            "consume_earlybird",
            f"{TZ} */15 * * * *",
            "shortlist.integrations.earlybird.consumer.consume_earlybird",
            "every 15 minutes: EarlyBird's jobs and alerts from Kafka (25 s or 500 messages)",
            retries=0,
            needs="EARLYBIRD_ENABLED",
        ),
        Schedule(
            "daily_followups",
            f"{TZ} 15 10 * * *",
            "shortlist.tracker.tasks.daily_followups",
            "10:15 IST: the day-5 checks, day-7 and day-14 follow-ups, day-21 closes",
        ),
        Schedule(
            "daily_reminders",
            f"{TZ} 0 11 * * *",
            "shortlist.tracker.tasks.daily_reminders",
            "11:00 IST: notifications and emails when something new is waiting on a user",
        ),
        Schedule(
            "maintenance",
            f"{TZ} 45 3 * * *",
            "shortlist.tasks.maintenance.maintenance",
            "03:45 IST: deletes old data (spec 3.3 retention); keeps Supabase awake",
        ),
    )
}
