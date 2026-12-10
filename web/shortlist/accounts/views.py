# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.contrib.auth import login
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import demo

DEMO_SESSION_S = 60 * 60


@require_http_methods(["GET", "POST"])
def demo_start(request: HttpRequest) -> HttpResponse:
    """GET: a page with the button. POST (CSRF-protected, so no other site can switch
    someone into the demo): sign in as the read-only demo account."""
    if not demo.enabled():
        raise Http404
    if request.method == "GET":
        return render(request, "account/demo.html")
    user = demo.ensure(timezone.now())
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    # A look around, not an account: the session row goes in an hour, not 30 days.
    request.session.set_expiry(DEMO_SESSION_S)
    return redirect("jobs")
