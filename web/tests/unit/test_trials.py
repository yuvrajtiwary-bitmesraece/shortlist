# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What the job page says about the next run (spec 3.12), without the database: the
reset time in both US seasons and the messages, word for word the AI service's
(ai/shortlist_ai/quota.py), so the page and a refused start agree."""

from datetime import UTC, datetime

import pytest

from shortlist.common import pacific
from shortlist.runs import trials


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "label"),
    [
        (utc(2026, 12, 7, 4, 30), "1:30 pm IST"),  # winter: PST
        (utc(2026, 7, 1, 4, 30), "12:30 pm IST"),  # US daylight time: PDT
        (utc(2026, 12, 7, 9, 30), "1:30 pm IST tomorrow"),  # today's reset has passed
        (utc(2026, 3, 8, 10, 0), "12:30 pm IST tomorrow"),  # clocks went forward today
        (utc(2026, 11, 1, 12, 0), "1:30 pm IST tomorrow"),  # clocks went back today
    ],
)
def test_the_reset_is_midnight_pacific_shown_in_india(now: datetime, label: str) -> None:
    assert pacific.reset_label(now) == label


def test_the_quota_day_is_the_pacific_day() -> None:
    assert str(pacific.today(utc(2026, 12, 7, 4, 30))) == "2026-12-06"


def test_the_messages_match_the_ai_service() -> None:
    assert trials.no_trials(2) == (
        "You've used your 2 free runs. Add your free Gemini key (2 minutes) to keep going."
    )
    assert trials.budget_used("1:30 pm IST") == (
        "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again "
        "after 1:30 pm IST."
    )
    assert trials.KEY_INVALID == (
        "Your Gemini key stopped working. Add it again (2 minutes) to keep going."
    )


@pytest.mark.parametrize(
    ("llm", "embed", "enough"),
    [(10, 2, True), (9, 800, False), (400, 1, False), (0, 0, False)],
)
def test_a_run_needs_ten_calls_and_two_embedding_requests(
    llm: int, embed: int, enough: bool
) -> None:
    assert trials.Budget(llm, embed, "1:30 pm IST").enough_for_a_run is enough
