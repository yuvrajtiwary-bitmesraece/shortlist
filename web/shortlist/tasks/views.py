# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Endpoints only QStash calls (spec 3.13, 7). Every request must carry a valid
`Upstash-Signature` for this exact URL and body; anything else gets 401. Vercel Cron's
endpoint is the exception: it carries `Authorization: Bearer <CRON_SECRET>` instead.

Replies tell QStash what to do next: 2xx stops, 5xx and 404 retry (a row may not be
committed yet), and 489 with `Upstash-NonRetryable-Error` stops a hopeless message.
"""

import hmac
import json
import logging
from uuid import UUID

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import qstash, runner
from .models import TaskRecord
from .schedules import SCHEDULES

logger = logging.getLogger(__name__)

NON_RETRYABLE = 489
DAILY = ("daily_followups", "daily_reminders", "maintenance")  # Vercel Cron runs these daily


def _reply(outcome: runner.Outcome) -> HttpResponse:
    if outcome.state == runner.DONE:
        return JsonResponse({"status": "done"})
    if outcome.state == runner.BUSY:
        return JsonResponse({"status": "running"}, status=202)
    if outcome.state == runner.MISSING:
        return JsonResponse({"status": "missing"}, status=404)
    if outcome.state == runner.REFUSED:
        response = JsonResponse({"status": "refused"}, status=NON_RETRYABLE)
        response["Upstash-NonRetryable-Error"] = "true"
        return response
    return JsonResponse({"status": "failed"}, status=500)


@csrf_exempt
@require_POST
def run_task(request: HttpRequest) -> HttpResponse:
    if not qstash.verify(request):
        return HttpResponse(status=401)
    qstash.count_delivery()
    try:
        body = json.loads(request.body)
        result_id = UUID(str(body["result_id"]))
    except (ValueError, KeyError, TypeError):
        response = JsonResponse({"status": "bad request"}, status=NON_RETRYABLE)
        response["Upstash-NonRetryable-Error"] = "true"
        return response
    return _reply(runner.run(result_id))


@csrf_exempt
@require_POST
def run_schedule(request: HttpRequest, name: str) -> HttpResponse:
    """A schedule's work runs right here (no second message); its row shows how it went."""
    if not qstash.verify(request):
        return HttpResponse(status=401)
    qstash.count_delivery()
    return _run(name)


def _run(name: str) -> HttpResponse:
    schedule = SCHEDULES.get(name)
    if schedule is None:
        return HttpResponse(status=404)
    record = TaskRecord.objects.create(task_path=schedule.task_path)
    return _reply(runner.run(record.pk))


def _cron_allowed(request: HttpRequest) -> bool:
    secret = settings.CRON_SECRET
    sent = request.headers.get("Authorization", "")
    return bool(secret) and hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode())


@require_GET
def run_cron(request: HttpRequest, name: str) -> HttpResponse:
    """Vercel Cron (web/vercel.json) calls this once a day for each daily schedule: the
    same work as the QStash schedule, so a site without QStash still sends its day-5
    checks, writes its follow-ups and clears old data. Vercel doesn't retry; a missed day
    is caught up the next (each application takes one step per pass)."""
    if not settings.CRON_SECRET:
        return JsonResponse({"status": "CRON_SECRET isn't set"}, status=503)
    if not _cron_allowed(request):
        return HttpResponse(status=401)
    if name not in DAILY:
        return HttpResponse(status=404)
    return _run(name)
