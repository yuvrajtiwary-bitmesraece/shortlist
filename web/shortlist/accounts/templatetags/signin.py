# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""{% in_app_browser as inapp %}: used by includes/google_signin.html (see browsers.py)."""

from typing import Any

from django import template

from shortlist.accounts.browsers import InAppBrowser
from shortlist.accounts.browsers import in_app_browser as detect

register = template.Library()


@register.simple_tag(takes_context=True)
def in_app_browser(context: dict[str, Any]) -> InAppBrowser | None:
    request = context.get("request")
    if request is None:
        return None
    return detect(request.headers.get("User-Agent", ""))
