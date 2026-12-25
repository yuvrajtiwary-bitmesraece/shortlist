# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Writes the signed-out landing page to static/landing.html, for the CDN to serve.

Django gives every signed-out visitor the same page, but the first one after a quiet
spell waited about 2.5 seconds for the function to start. As a file on the CDN the page
needs no function: vercel.json sends "/" here unless the visitor has a session cookie, a
message waiting, or a ?next=.

Two things on it did depend on the visitor: the CSRF token in the sign-in and demo forms,
and the note for apps' built-in browsers. The file has plain links in their place, and
common/views.py landing_actions swaps the real forms in once the page has loaded. That
request also wakes the function, so it's ready by the time the visitor clicks.

Runs in the build, before collectstatic (scripts/vercel_build.py).
"""

import os
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.management.base import BaseCommand
from django.template.loader import render_to_string
from django.test import RequestFactory


def landing_html(host: str) -> str:
    request = RequestFactory().get("/", secure=True, headers={"host": host})
    request.user = AnonymousUser()
    # An empty token: a real one would be the same for everyone, and useless without the
    # cookie that goes with it. app.js takes the token from the cookie.
    return render_to_string("home.html", {"prebuilt": True, "csrf_token": ""}, request)


class Command(BaseCommand):
    help = "Write the signed-out landing page to static/landing.html."
    requires_system_checks = []  # needs no database, and the build has just run them

    def handle(self, *args: Any, **options: Any) -> None:
        # The live site's own name, not this deployment's: it goes in the link preview.
        host = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") or "localhost"
        page = Path(settings.BASE_DIR) / "static" / "landing.html"
        page.write_text(landing_html(host), encoding="utf-8", newline="\n")
        self.stdout.write(f"Wrote {page} ({page.stat().st_size:,} bytes) for {host}")
