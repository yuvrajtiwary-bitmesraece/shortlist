# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import logging

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from . import status

logger = logging.getLogger(__name__)

# Speculation rules (Chrome, Edge): a page's HTML is fetched the moment a link is
# pressed, so it's usually there by the time the click ends. Prefetch only, never
# prerender: that would run a job page's scripts, and with them its calls to the AI
# service. "conservative" waits for the press, so nothing is fetched for a link the
# user only passed over. Only pages whose GET changes nothing are listed: never
# /notifications (opening it marks them read), /demo, /eb/, sign-in pages, or a job's
# and an application's parts (/jobs/<id>/...).
SPECULATION_RULES = {
    "prefetch": [
        {
            "where": {
                "and": [
                    {
                        "href_matches": [
                            "/",
                            "/jobs/*",
                            "/applications",
                            "/applications/*",
                            "/stats",
                            "/onboarding/",
                            "/settings",
                            "/status",
                            "/privacy",
                        ]
                    },
                    {"not": {"href_matches": ["/jobs/*/*", "/applications/*/*"]}},
                ]
            },
            "eagerness": "conservative",
        }
    ]
}


@require_GET
def speculation_rules(request: HttpRequest) -> JsonResponse:
    """The rules every page names in its Speculation-Rules header (ops/middleware.py).
    The same for everyone, so browsers and Vercel's edge keep it for a day."""
    response = JsonResponse(SPECULATION_RULES, content_type="application/speculationrules+json")
    response["Cache-Control"] = "public, max-age=86400, s-maxage=86400"
    return response


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Liveness plus a database round trip. 503 when the database can't be reached."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        db_ok = True
    except DatabaseError:
        logger.exception("health check: database unreachable")
        db_ok = False

    response = JsonResponse(
        {
            "status": "ok" if db_ok else "degraded",
            "database": "ok" if db_ok else "unreachable",
            "version": settings.GIT_SHA,
        },
        status=200 if db_ok else 503,
    )
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def status_page(request: HttpRequest) -> HttpResponse:
    """Staff only (ADMIN_EMAILS); everyone else gets a plain 404, as if it weren't there."""
    if not request.user.is_staff:
        raise Http404
    response = render(request, "ops/status.html", status.collect(timezone.now()))
    response["Cache-Control"] = "no-store"
    return response
