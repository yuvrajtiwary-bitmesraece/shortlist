# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Create or update Shortlist's QStash schedules (spec 3.13). Safe to run again: each
schedule has a fixed id ("shortlist-…"), and QStash overwrites a schedule created with
an id it already has.

    uv run python manage.py setup_schedules --dry-run   # show what would be sent
    uv run python manage.py setup_schedules             # create or update them
"""

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from shortlist.tasks import qstash
from shortlist.tasks.schedules import ID_PREFIX, SCHEDULES


class Command(BaseCommand):
    help = "Create or update Shortlist's QStash schedules (idempotent)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Show them; send nothing.")

    def handle(self, *args: Any, **options: Any) -> None:
        base = settings.WEB_BASE_URL
        wanted = [s for s in SCHEDULES.values() if s.wanted]
        for schedule in SCHEDULES.values():
            if not schedule.wanted:
                self.stdout.write(
                    f"{schedule.schedule_id}: skipped, {schedule.needs} is off. If it exists "
                    "from before, delete it in the Upstash console (it costs 96 messages a day)."
                )
                continue
            self.stdout.write(
                f"{schedule.schedule_id}: {schedule.cron} → {qstash.endpoint(schedule.path)}"
                f"  ({schedule.about})"
            )
        if options["dry_run"]:
            return
        if not settings.QSTASH_TOKEN:
            raise CommandError("QSTASH_TOKEN isn't set: copy it from the Upstash console.")
        if not base.startswith("https://"):
            raise CommandError(
                f"WEB_BASE_URL is {base}: QStash can only call a public https URL. Run this "
                "with the deployed site's values."
            )
        client = qstash.client()
        for schedule in wanted:
            client.schedule.create(
                destination=qstash.endpoint(schedule.path),
                cron=schedule.cron,
                schedule_id=schedule.schedule_id,
                retries=schedule.retries,
            )
            self.stdout.write(self.style.SUCCESS(f"✓ {schedule.schedule_id}"))
        others = [
            s.schedule_id
            for s in client.schedule.list()
            if s.schedule_id.startswith(ID_PREFIX)
            and s.schedule_id.removeprefix(ID_PREFIX).replace("-", "_") not in SCHEDULES
        ]
        for stale in others:
            self.stdout.write(
                self.style.WARNING(
                    f"{stale} isn't one of Shortlist's schedules any more. Delete it in the "
                    "Upstash console if nothing else uses it."
                )
            )
