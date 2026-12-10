# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Static file URLs that browsers may keep for a year.

Vercel serves STATIC_ROOT from its CDN with `max-age=0, must-revalidate`, so every page
view re-checks every script, stylesheet and icon. Each URL from `{% static %}` now
carries the deploy's commit (`/static/js/run.js?v=fe608ffc4b4f`), and vercel.json tells
browsers to keep any `/static/…?v=…` for a year: a new deploy is a new URL, so nobody
gets yesterday's CSS with today's HTML.

Fonts keep their plain URL: app.css asks for them by relative path (no version), and
base.html's preload must ask for exactly the same URL or the font downloads twice.
vercel.json gives `/static/fonts/` its own long cache instead. Locally and in tests
(GIT_SHA "local") URLs stay plain.
"""

from django.conf import settings
from django.contrib.staticfiles.storage import StaticFilesStorage

UNVERSIONED = ("fonts/",)


class VersionedStaticFilesStorage(StaticFilesStorage):
    def url(self, name: str | None) -> str:
        url = super().url(name)
        version = settings.GIT_SHA
        if not version or version == "local" or (name or "").startswith(UNVERSIONED):
            return url
        return f"{url}{'&' if '?' in url else '?'}v={version}"
