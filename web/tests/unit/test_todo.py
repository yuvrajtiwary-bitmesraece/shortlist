# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The "Waiting on you" list (tracker/_todo.html): each kind gets its own icon and link, the count
shows how many there are past the six shown, and "all caught up" only where asked."""

import re
from datetime import UTC, datetime

from django.template.loader import render_to_string

from shortlist.tracker.todo import Todo

WHEN = datetime(2026, 12, 1, tzinfo=UTC)


def item(kind: str, title: str) -> Todo:
    return Todo(kind, title, "Backend Engineer · ready today.", f"/jobs/{kind}", WHEN)


def render(**context: object) -> str:
    return render_to_string("tracker/_todo.html", context)


def test_each_kind_is_a_link_with_its_icon() -> None:
    kinds = ["review", "apply", "check", "followup", "close"]
    html = render(todo=[item(k, f"Thing {k}") for k in kinds], todo_total=5)
    assert "Waiting on you" in html
    assert re.findall(r'data-kind="(\w+)"', html) == kinds
    for kind in kinds:
        assert f'href="/jobs/{kind}"' in html
    assert html.count("<svg") == 2 * len(kinds)  # an icon and an arrow each
    assert ">5<" in html.replace(" ", "")
    assert "style=" not in html  # CSP: no inline styles


def test_the_count_says_how_many_are_hidden() -> None:
    html = render(todo=[item("apply", f"Apply to {n}") for n in range(6)], todo_total=9)
    assert "6 of 9" in html


def test_nothing_waiting() -> None:
    assert render(todo=[], todo_total=0).strip() == ""  # the Jobs inbox: nothing at all
    home = render(todo=[], todo_total=0, todo_empty=True)
    assert "You're all caught up" in home and "Waiting on you" not in home


def test_titles_are_escaped() -> None:
    html = render(todo=[item("apply", "Apply to <b>Evil</b>")], todo_total=1)
    assert "<b>Evil</b>" not in html and "&lt;b&gt;Evil&lt;/b&gt;" in html
