# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from shortlist.tracker import todo


def home(request: HttpRequest) -> HttpResponse:
    """Landing page: the pitch and how it works for visitors; for signed-in users, a
    welcome and what's waiting on them."""
    context = {}
    if request.user.is_authenticated:
        items, total = todo.for_user(request.user, timezone.now())
        context = {"todo": items, "todo_total": total, "todo_empty": True}
    return render(request, "home.html", context)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    """A form sent from a page that was open before a sign-in (or the demo) carries an
    old token. app.js sends the current one, so this is rare; when it happens, say what
    to do instead of Django's bare 403. An HTMX request reloads its page instead."""
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse(status=403)
        response["HX-Refresh"] = "true"
        return response
    back = request.headers.get("Referer", "")
    if not url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        back = ""
    return render(request, "403_csrf.html", {"back": back}, status=403)
