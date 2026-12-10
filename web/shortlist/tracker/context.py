# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The header's unread-notifications count. Lazy: the query runs only when a template
shows it (full pages), not for HTMX partials."""

from collections.abc import Callable
from typing import Any

from django.http import HttpRequest

from . import notify


def unread(request: HttpRequest) -> dict[str, Callable[[], int]]:
    user: Any = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"unread_notifications": lambda: notify.unread_count(user)}
