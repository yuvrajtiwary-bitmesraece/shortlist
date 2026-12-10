# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Run the daily follow-up pass by hand (runbook): now, or as if it were another time.

uv run python manage.py run_followups
uv run python manage.py run_followups --now 2026-12-20T10:15+05:30
"""

from datetime import datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from shortlist.tracker import followups


class Command(BaseCommand):
    help = "Run the daily follow-up pass (day-5 checks, follow-ups, closes)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--now", default="", help="An ISO time with a UTC offset.")

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now()
        if options["now"]:
            try:
                now = datetime.fromisoformat(options["now"])
            except ValueError as exc:
                raise CommandError(
                    "--now must be an ISO time, like 2026-12-20T10:15+05:30"
                ) from exc
            if timezone.is_naive(now):
                raise CommandError("--now needs a UTC offset, like +05:30.")
        result = followups.run_due(now)
        self.stdout.write(
            f"Done {result.done}, couldn't finish {result.failed}"
            + (" (more are due: run it again)" if result.more else "")
        )
