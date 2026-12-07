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
