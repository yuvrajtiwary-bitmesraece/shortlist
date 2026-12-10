# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from typing import Any

from django.http import HttpRequest

from . import demo

# Which header link a page belongs to, by URL name (base.html marks it aria-current).
NAV_SECTIONS = {
    "jobs": {"jobs", "jobs_new", "job_detail"},
    "applications": {"applications", "application"},
    "stats": {"stats"},
    "evidence": {"onboarding", "onboarding_resume", "onboarding_confirm", "onboarding_done"},
    "settings": {"settings", "key_page"},
    "notifications": {"notifications"},
    "status": {"status"},
}


def demo_flags(request: HttpRequest) -> dict[str, Any]:
    """`in_demo` for the read-only banner, `demo_enabled` for "Try the demo"."""
    return {"in_demo": demo.is_demo(getattr(request, "user", None)), "demo_enabled": demo.enabled()}


def nav(request: HttpRequest) -> dict[str, str]:
    """`nav_section`: the header link for this page, or "" when none fits."""
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    for section, names in NAV_SECTIONS.items():
        if name in names:
            return {"nav_section": section}
    return {"nav_section": ""}
