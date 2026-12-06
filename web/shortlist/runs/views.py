import json
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from .ai_tokens import USER_TOKEN_TTL, issue_user_token
from .models import Run, RunEvent

MAX_EVENTS_PER_POLL = 200


@require_POST
def ai_token(request: HttpRequest) -> JsonResponse:
    """Give the signed-in browser a 10-minute token for the AI service.

    POST only, so Django's CSRF check applies: another site can't mint a token
    with the user's session cookie.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in first."}, status=401)
    response = JsonResponse(
        {
            "token": issue_user_token(request.user.pk),
            "expires_in": int(USER_TOKEN_TTL.total_seconds()),
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def run_events(request: HttpRequest, run_id: UUID) -> HttpResponse:
    """Polling fallback (spec 3.16): the run's events after `after`, as HTMX
    out-of-band swaps that append to the timeline and re-arm (or stop) the poller."""
    run = get_object_or_404(Run, id=run_id, user=request.user)
    try:
        after = max(int(request.GET.get("after", "0")), 0)
    except ValueError:
        after = 0
    events = list(run.events.filter(seq__gt=after).order_by("seq")[:MAX_EVENTS_PER_POLL])
    question = None
    if run.status == Run.Status.AWAITING_INPUT:
        asked = run.events.filter(type=RunEvent.Type.AWAITING_INPUT).order_by("-seq").first()
        question = asked.data if asked else None
    response = render(
        request,
        "runs/_events.html",
        {
            "run": run,
            "events": events,
            "last_seq": events[-1].seq if events else after,
            "question": question,
            "polling": run.status in Run.ACTIVE,
        },
    )
    if run.is_finished or run.status == Run.Status.AWAITING_INPUT:
        response["HX-Trigger"] = json.dumps({"run-stopped": {"status": run.status}})
    return response
