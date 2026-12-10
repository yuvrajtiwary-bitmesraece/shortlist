# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The privacy page (public), export and delete everything (spec 7)."""

import json
from typing import cast

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from shortlist.accounts.models import User
from shortlist.keys.models import SecurityEvent

from . import services

CONFIRM_WORD = "delete"


@require_GET
def privacy_page(request: HttpRequest) -> HttpResponse:
    return render(request, "privacy/page.html")


@login_required
@require_POST
def export(request: HttpRequest) -> HttpResponse:
    user = cast("User", request.user)
    now = timezone.now()
    data = services.export_data(user, now)
    SecurityEvent.objects.create(user=user, type=SecurityEvent.Type.EXPORT)
    body = json.dumps(data, cls=DjangoJSONEncoder, ensure_ascii=False, indent=2)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="shortlist-export-{now:%Y-%m-%d}.json"'
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_http_methods(["GET", "POST"])
def delete(request: HttpRequest) -> HttpResponse:
    error = ""
    if request.method == "POST":
        if request.POST.get("confirm", "").strip().lower() != CONFIRM_WORD:
            error = f'Type "{CONFIRM_WORD}" to confirm.'
        else:
            try:
                services.delete_everything(cast("User", request.user))
            except services.DeleteFailed as exc:
                error = exc.message
            else:
                logout(request)
                messages.success(request, "Everything is deleted. You're signed out.")
                return redirect("home")
    return render(request, "privacy/delete.html", {"error": error, "word": CONFIRM_WORD})
