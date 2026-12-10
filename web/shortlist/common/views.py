# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from shortlist.tracker import todo


def home(request: HttpRequest) -> HttpResponse:
    """Landing page: the pitch and how it works for visitors; for signed-in users, a
    welcome and what's waiting on them."""
    context = {}
    if request.user.is_authenticated:
        items, total = todo.for_user(request.user, timezone.now())
        context = {"todo": items, "todo_total": total, "todo_empty": True}
    return render(request, "home.html", context)
