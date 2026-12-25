# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""How a job is named on every page."""

import pytest

from shortlist.jobs.models import Job


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        (
            "Customer Engineering | Pre-sales & Post-sales |",
            "Customer Engineering | Pre-sales & Post-sales",
        ),
        ("Software Engineer -", "Software Engineer"),
        ("Software Engineer - Intern", "Software Engineer - Intern"),
        ("Developer (C++)", "Developer (C++)"),
        ("", "Untitled job"),
        (" | ", "Untitled job"),
    ],
)
def test_a_title_loses_the_separator_it_ends_with(title: str, shown: str) -> None:
    assert Job(title=title).display_title == shown
    assert Job(parsed={"title": title}).display_title == shown
