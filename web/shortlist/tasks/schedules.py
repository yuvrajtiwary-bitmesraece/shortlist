"""Shortlist's QStash schedules (spec 3.13), created by `manage.py setup_schedules`.

Times are IST through QStash's `CRON_TZ=` prefix. The free plan allows 10 active
schedules per account; EarlyBird uses 3 of them. EarlyBird's consumer schedule arrives
with the EarlyBird integration (Block 10).
"""

from dataclasses import dataclass

TZ = "CRON_TZ=Asia/Kolkata"
ID_PREFIX = "shortlist-"  # the QStash account is shared with EarlyBird


@dataclass(frozen=True)
class Schedule:
    name: str
    cron: str
    task_path: str
    about: str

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
            "daily_followups",
            f"{TZ} 15 10 * * *",
            "shortlist.tracker.tasks.daily_followups",
            "10:15 IST: the day-5 checks, day-7 and day-14 follow-ups, day-21 closes",
        ),
        Schedule(
            "maintenance",
            f"{TZ} 45 3 * * *",
            "shortlist.tasks.maintenance.maintenance",
            "03:45 IST: deletes old data (spec 3.3 retention); keeps Supabase awake",
        ),
    )
}
