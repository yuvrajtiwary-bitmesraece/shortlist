# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird pages and endpoints (spec 3.14, 3.16).

- POST /internal/earlybird/link: EarlyBird's bot redeems a link code (HMAC-signed).
- POST /internal/earlybird/prepared/<run id>: QStash's callback after a background run.
- /settings/earlybird: the Settings card (connect, auto-prepare, disconnect), via HTMX.
- /eb/<postingId>: the alert's "Prepare in Shortlist" button.
"""

import json
import logging
import time
from typing import Any, cast
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from shortlist.accounts.models import User
from shortlist.jobs.models import Job, UserJob
from shortlist.keys.models import ApiCredential
from shortlist.profiles.services import get_profile
from shortlist.tasks import qstash

from . import autoprepare, linking, signing
from .models import EarlyBirdLink

logger = logging.getLogger(__name__)

MAX_CODE = 20
BAD_SCORE = "Choose a score from 0 to 100."


# --- Called by EarlyBird and QStash ---


@csrf_exempt
@require_POST
def link(request: HttpRequest) -> HttpResponse:
    if not settings.EARLYBIRD_ENABLED:
        return JsonResponse({"error": "not found"}, status=404)
    header = request.headers.get(signing.HEADER, "")
    secret = settings.EARLYBIRD_SHARED_SECRET
    if not signing.verify(header, request.body, secret, int(time.time())):
        return JsonResponse({"error": "bad signature"}, status=401)
    try:
        data = json.loads(request.body)
        code = data["code"]
        earlybird_user_id = data["earlybirdUserId"]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "send code and earlybirdUserId"}, status=400)
    if (
        isinstance(earlybird_user_id, str)
        and earlybird_user_id.isascii()
        and earlybird_user_id.isdigit()
    ):
        earlybird_user_id = int(earlybird_user_id)
    valid = (
        isinstance(code, str)
        and 0 < len(code) <= MAX_CODE
        and isinstance(earlybird_user_id, int)
        and not isinstance(earlybird_user_id, bool)
        and earlybird_user_id > 0
    )
    if not valid:
        return JsonResponse({"error": "send code and earlybirdUserId"}, status=400)
    try:
        linking.redeem(code, earlybird_user_id, timezone.now())
    except linking.LinkRefused:
        return JsonResponse({"error": "That code didn't work or expired."}, status=404)
    return JsonResponse({"status": "linked"})


@csrf_exempt
@require_POST
def prepared(request: HttpRequest, run_id: UUID) -> HttpResponse:
    """QStash's callback (and failure callback) after the AI service answered."""
    if not qstash.verify(request):
        return HttpResponse(status=401)
    qstash.count_delivery()
    return JsonResponse({"status": autoprepare.finish(run_id, timezone.now())})


# --- The alert button ---


@login_required
@require_GET
def open_posting(request: HttpRequest, posting_id: UUID) -> HttpResponse:
    job = Job.objects.filter(eb_posting_id=str(posting_id)).first()
    if job is None:
        return render(request, "earlybird/not_yet.html", status=404)
    UserJob.objects.get_or_create(
        user=cast("User", request.user), job=job, defaults={"origin": UserJob.Origin.EARLYBIRD}
    )
    return redirect("job_detail", job.id)


# --- Settings card ---


def card_context(user: User, error: str = "") -> dict[str, Any]:
    if not linking.available():
        return {"earlybird": None}
    now = timezone.now()
    profile = get_profile(user)
    code = linking.live_code(user, now)
    has_key = ApiCredential.objects.filter(
        user=user, provider="gemini", status=ApiCredential.Status.OK
    ).exists()
    return {
        "earlybird": {
            "link": EarlyBirdLink.objects.filter(user=user).first(),
            "code": code,
            "deep_link": linking.deep_link(code.code) if code else "",
            "bot": settings.EARLYBIRD_BOT_USERNAME,
            "auto_prepare": profile.auto_prepare,
            "min_score": profile.auto_prepare_min_score,
            "has_key": has_key,
            "daily_limit": autoprepare.DAILY_LIMIT,
            "error": error,
        }
    }


@login_required
@require_http_methods(["GET", "POST"])
def card(request: HttpRequest) -> HttpResponse:
    user = cast("User", request.user)
    if not linking.available():
        return HttpResponse(status=404)
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "connect":
            linking.new_code(user, timezone.now())
        elif action == "disconnect":
            linking.unlink(user)
        elif action == "auto_prepare":
            error = _save_auto_prepare(user, request.POST)
        else:
            return HttpResponse(status=400)
    status = 422 if error else 200  # 422: base.html has HTMX draw it, so the card shows why
    return render(request, "earlybird/_card.html", card_context(user, error), status=status)


def _save_auto_prepare(user: User, data: Any) -> str:
    raw = str(data.get("min_score", "")).strip()
    if not (raw.isascii() and raw.isdigit()) or not 0 <= int(raw) <= 100:
        return BAD_SCORE
    profile = get_profile(user)
    profile.auto_prepare = data.get("auto_prepare") == "on"
    profile.auto_prepare_min_score = int(raw)
    profile.save(update_fields=["auto_prepare", "auto_prepare_min_score", "updated_at"])
    return ""
