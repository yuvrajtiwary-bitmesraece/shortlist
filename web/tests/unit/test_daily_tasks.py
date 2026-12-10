# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The daily passes hand what's left to a fresh task only through QStash (delta
2026-12-09): the immediate backend runs an enqueued task inside the one enqueuing it, so
the hand-on shared one function and could run past Vercel's 300 s."""

from datetime import datetime
from typing import Any

import pytest

from shortlist.tracker import followups, reminders, tasks

NOW = "2026-12-20T10:15:00+05:30"


@pytest.mark.parametrize(("backend", "hands_on"), [("immediate", False), ("qstash", True)])
def test_only_qstash_hands_on(settings: Any, backend: str, hands_on: bool) -> None:
    settings.TASKS_BACKEND = backend
    assert tasks._hand_on() is hands_on


def test_without_qstash_a_pass_that_ran_out_of_time_stops(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.TASKS_BACKEND = "immediate"
    calls: list[datetime] = []

    def due(now: datetime, *, deadline: float) -> followups.Pass:
        calls.append(now)
        return followups.Pass(done=3, failed=0, more=True)

    def daily(now: datetime, *, deadline: float) -> reminders.Pass:
        calls.append(now)
        return reminders.Pass(1, 1, 0, 0, more=True)

    monkeypatch.setattr(followups, "run_due", due)
    monkeypatch.setattr(reminders, "run_daily", daily)
    assert tasks.daily_followups.call(now=NOW)["more"] is True
    assert tasks.daily_reminders.call(now=NOW)["more"] is True
    assert len(calls) == 2  # one pass each: nothing ran again inside them
