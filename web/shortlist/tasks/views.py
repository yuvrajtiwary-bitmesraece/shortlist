"""Endpoints only QStash calls (spec 3.13, 7). Every request must carry a valid
`Upstash-Signature` for this exact URL and body; anything else gets 401.

Replies tell QStash what to do next: 2xx stops, 5xx and 404 retry (a row may not be
committed yet), and 489 with `Upstash-NonRetryable-Error` stops a hopeless message.
"""

import json
import logging
from uuid import UUID

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import qstash, runner
from .models import TaskRecord
from .schedules import SCHEDULES

logger = logging.getLogger(__name__)

NON_RETRYABLE = 489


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
    schedule = SCHEDULES.get(name)
    if schedule is None:
        return HttpResponse(status=404)
    record = TaskRecord.objects.create(task_path=schedule.task_path)
    return _reply(runner.run(record.pk))
