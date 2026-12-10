# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The demo account is read-only (spec 3.2): see demo.py."""

import re
from collections.abc import Callable

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.shortcuts import redirect
from django.templatetags.static import static
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme

from shortlist.common import outside

from . import demo

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
ALLOWED_WRITES = ("/accounts/logout/",)  # signing out of the demo
PDF = re.compile(r"^/resumes/[0-9a-f-]{36}/pdf$")
SAMPLE_PDF = "demo/asha-verma-resume.pdf"


class DemoMiddleware:
    """For the demo account only: writes are refused with a friendly note, every other
    request runs in a transaction that's rolled back, and outside calls are refused
    (outside.guard). Everyone else passes straight through."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if not demo.is_demo(getattr(request, "user", None)):
            return self.get_response(request)
        if request.method not in SAFE_METHODS and request.path not in ALLOWED_WRITES:
            return refuse(request)
        if PDF.match(request.path):
            return redirect(static(SAMPLE_PDF))  # one sample PDF, not Storage
        token = outside.block()
        try:
            with transaction.atomic():
                try:
                    response = self.get_response(request)
                except outside.DemoBlocked:
                    response = refuse(request)
                transaction.set_rollback(True)
        finally:
            outside.unblock(token)
        return response

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """A view that tried an outside call gets the same note, not an error page."""
        if isinstance(exception, outside.DemoBlocked):
            return refuse(request)
        return None


def refuse(request: HttpRequest) -> HttpResponse:
    if request.path == "/ai/token" or "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"error": demo.MESSAGE}, status=403)
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse(
            f'<p class="toast toast-info">{escape(demo.MESSAGE)}</p>', status=200
        )
        response["HX-Retarget"] = "#demo-notice"
        response["HX-Reswap"] = "innerHTML"
        return response
    messages.info(request, demo.MESSAGE)
    back = request.headers.get("Referer", "")
    if back and url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(back)
    return redirect("jobs")
