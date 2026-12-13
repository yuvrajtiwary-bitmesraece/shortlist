# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Apps' built-in browsers, where Google refuses to sign anyone in.

A link tapped inside LinkedIn, Instagram or Facebook opens in the app's own browser (an
embedded webview). Google answers a sign-in from one with "Error 403:
disallowed_useragent", so the sign-in button there would only lead to that page. Most
visitors come from a LinkedIn post, so the sign-in box says how to open the page in a
real browser instead.
"""

import re
from dataclasses import dataclass

# Named apps first, so the note can say which one. "; wv)" is Android's own mark for an
# embedded webview (Chrome and Chrome Custom Tabs, which Google allows, never send it).
_APPS = (
    ("LinkedIn", re.compile(r"LinkedInApp")),
    ("Instagram", re.compile(r"Instagram")),
    ("Facebook", re.compile(r"FBAN/|FBAV/|FB_IAB/")),
    ("Snapchat", re.compile(r"Snapchat")),
    ("TikTok", re.compile(r"musical_ly|BytedanceWebview|TikTok")),
    ("LINE", re.compile(r"\bLine/")),
    ("", re.compile(r"; wv\)")),
)


@dataclass(frozen=True)
class InAppBrowser:
    app: str  # "" when only the webview mark gave it away
    android: bool


def in_app_browser(user_agent: str) -> InAppBrowser | None:
    """The app whose built-in browser this is, or None for a real browser."""
    for app, pattern in _APPS:
        if pattern.search(user_agent):
            return InAppBrowser(app=app, android="Android" in user_agent)
    return None
