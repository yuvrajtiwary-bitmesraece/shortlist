# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Long lists a page at a time (`?page=2`), newest first. No count: one row past the page
says whether there are older ones."""

from dataclasses import dataclass

from django.db.models import Model, QuerySet
from django.http import HttpRequest

LAST_PAGE = 1000


@dataclass(frozen=True)
class Page[M: Model]:
    rows: list[M]
    number: int
    older: int | None  # the next page's number, if there is one

    @property
    def newer(self) -> int | None:
        return self.number - 1 if self.number > 1 else None


def number_of(request: HttpRequest) -> int:
    """The page asked for; anything odd is the first."""
    raw = request.GET.get("page", "")
    return int(raw) if raw.isascii() and raw.isdigit() and 0 < int(raw[:5]) <= LAST_PAGE else 1


def page_of[M: Model](found: QuerySet[M], number: int, size: int) -> Page[M]:
    """Page `number` of `found`; past the end (its last row was deleted), the first."""
    start = (number - 1) * size
    rows = list(found[start : start + size + 1])
    if not rows and number > 1:
        return page_of(found, 1, size)
    return Page(rows[:size], number, number + 1 if len(rows) > size else None)
