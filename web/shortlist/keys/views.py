# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Guided key screens, /keys/<provider> (spec 3.12).

The paste box is a password field: the key is never shown back, never logged and never
sent to the browser again; the page only ever shows its last 4 characters.
"""

from typing import Any, cast

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.profiles.forms import INPUT

from . import guides, own, services, validators

TOO_MANY_CHECKS = "That's 10 key checks in an hour. Try again in a while."


class KeyForm(forms.Form):
    key = forms.CharField(
        label="Your key",
        max_length=1000,
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": INPUT,
                "autocomplete": "off",
                "spellcheck": "false",
                "autocapitalize": "off",
            }
        ),
    )

    def clean_key(self) -> str:
        try:
            return services.clean_key(self.cleaned_data["key"])
        except services.KeyFormatError as exc:
            raise forms.ValidationError(exc.message) from exc


def _next(request: HttpRequest) -> str:
    """A page of this site to go back to once the key is saved; "" for anything else."""
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target.startswith("/") and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return ""


@login_required
@require_http_methods(["GET", "POST"])
def key_page(request: HttpRequest, provider: str) -> HttpResponse:
    guide = guides.GUIDES.get(provider)
    if guide is None:
        raise Http404
    user = cast("User", request.user)
    page = reverse("key_page", args=[provider])
    next_url = _next(request)
    form = KeyForm()
    open_fix = ""
    if request.method == "POST" and request.POST.get("action") == "delete":
        if services.remove(user, provider):
            messages.success(
                request,
                f"Your {guide.name} key is deleted from Shortlist. To turn it off everywhere, "
                f"roll it on {guide.site_label} too.",
            )
        return redirect(page)
    if request.method == "POST":
        form = KeyForm(request.POST)
        if form.is_valid():
            now = timezone.now()
            key = form.cleaned_data["key"]
            if not ratelimit.hit(user, ratelimit.KEY_VALIDATIONS, now):
                form.add_error("key", TOO_MANY_CHECKS)
            else:
                result = validators.check(provider, key)
                if result.ok:
                    services.save(user, provider, key, now=now)
                    messages.success(request, f"✓ Connected to {guide.name}.")
                    return redirect(next_url or page)
                form.add_error("key", result.message)
                open_fix = result.fix
    credential = services.get(user, provider)
    context: dict[str, Any] = {
        "guide": guide,
        "credential": credential,
        "used_up": credential is not None and own.is_used_up(credential),
        "form": form,
        "next": next_url,
        "open_fix": open_fix,
    }
    return render(request, "keys/key_page.html", context)
