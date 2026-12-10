# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Settings → Reminders: turning browser notifications on for a device, email on or off,
a test of each, the one-click "stop these emails" link, and the service worker that
shows notifications (served from the site's root so it can show them for any page)."""

import json
from typing import Any, cast

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from shortlist.accounts.models import User
from shortlist.common import ratelimit

from . import reminders, webpush
from .models import PushSubscription, Reminders

TOO_MANY_TESTS = "That's enough tests for today. Try again tomorrow."


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def card_context(user: User) -> dict[str, Any]:
    # Read only: a page view never writes. No row yet means the default, email on.
    email_on = Reminders.objects.filter(user=user).values_list("email", flat=True).first()
    return {
        "reminders": {
            "push_key": webpush.public_key(),
            "devices": PushSubscription.objects.filter(user=user).count(),
            "email_available": reminders.email_available(),
            "email_on": True if email_on is None else email_on,
            "email": user.email,
        }
    }


# --- Browser notifications ---


def _key_ok(value: Any, size: int) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= 200:
        return False
    try:
        raw = webpush.b64decode(value)
    except ValueError:
        return False
    return len(raw) == size


def _subscription(request: HttpRequest) -> dict[str, str] | None:
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    endpoint = data.get("endpoint")
    raw_keys = data.get("keys")
    keys: dict[str, Any] = raw_keys if isinstance(raw_keys, dict) else {}
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(endpoint, str) or len(endpoint) > 1000:
        return None
    if not webpush.allowed_endpoint(endpoint):
        return None
    if not isinstance(p256dh, str) or not isinstance(auth, str):
        return None
    if not _key_ok(p256dh, 65) or not _key_ok(auth, 16):
        return None
    raw_device = data.get("device")
    device = raw_device[:80] if isinstance(raw_device, str) else ""
    return {"endpoint": endpoint, "p256dh": p256dh, "auth": auth, "device": device}


@login_required
@require_POST
def push_subscribe(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    found = _subscription(request)
    if found is None:
        return JsonResponse({"error": "That isn't a browser subscription we can use."}, status=400)
    # The same browser signed in as someone else moves over to them.
    PushSubscription.objects.update_or_create(
        endpoint=found["endpoint"],
        defaults={**found, "user": user, "failures": 0},
    )
    mine = PushSubscription.objects.filter(user=user).order_by("-created_at")
    for old in mine[reminders.MAX_DEVICES :]:
        old.delete()
    return JsonResponse({"devices": mine.count()})


@login_required
@require_POST
def push_remove(request: HttpRequest) -> HttpResponse:
    try:
        endpoint = json.loads(request.body or b"{}").get("endpoint", "")
    except (ValueError, UnicodeDecodeError, AttributeError):
        endpoint = ""
    if isinstance(endpoint, str) and endpoint:
        PushSubscription.objects.filter(user=_user(request), endpoint=endpoint).delete()
    return JsonResponse({"devices": PushSubscription.objects.filter(user=_user(request)).count()})


@login_required
@require_POST
def push_test(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    if not webpush.available():
        return JsonResponse({"error": "Notifications aren't set up on this site yet."}, status=503)
    if not ratelimit.hit(user, ratelimit.REMINDER_TESTS):
        return JsonResponse({"error": TOO_MANY_TESTS}, status=429)
    sent = reminders.send_test_push(user)
    if not sent:
        return JsonResponse(
            {"error": "It didn't go through. Turn notifications off and on again here."},
            status=502,
        )
    return JsonResponse({"sent": sent})


# --- Email ---


@login_required
@require_http_methods(["GET", "POST"])
def email_row(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    note, error = "", ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action in ("on", "off"):
            Reminders.objects.update_or_create(user=user, defaults={"email": action == "on"})
        elif action == "test":
            if not reminders.email_available():
                error = "Email reminders aren't set up on this site yet."
            elif not ratelimit.hit(user, ratelimit.REMINDER_TESTS):
                error = TOO_MANY_TESTS
            elif reminders.send_test_email(user):
                note = f"Sent to {user.email}. Check your inbox (and Spam, the first time)."
            else:
                error = "It didn't go through. Try again in a few minutes."
    context = {**card_context(user), "note": note, "error": error}
    return render(request, "tracker/_reminders_email.html", context)


@csrf_exempt  # the link in the email is the key; mail apps' one-click stop posts here
@require_http_methods(["GET", "POST"])
def stop(request: HttpRequest, token: str) -> HttpResponse:
    user = reminders.user_for_stop(token)
    if user is None:
        return render(request, "tracker/reminders_stop.html", {"invalid": True}, status=404)
    stopped = False
    if request.method == "POST":
        Reminders.objects.update_or_create(user=user, defaults={"email": False})
        stopped = True
    context = {"email": user.email, "stopped": stopped, "token": token}
    return render(request, "tracker/reminders_stop.html", context)


# --- The service worker ---


SERVICE_WORKER = settings.BASE_DIR / "static" / "sw.js"


@require_GET
def service_worker(request: HttpRequest) -> HttpResponse:
    """Local and Docker only: on Vercel, vercel.json rewrites /sw.js to the static file,
    so the CDN answers and no function runs."""
    script = SERVICE_WORKER.read_text(encoding="utf-8")
    response = HttpResponse(script, content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    return response
