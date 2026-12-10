# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Links that open an email ready to send (spec 3.8). Nothing is sent from here: Gmail
opens with the fields filled in and the user presses Send.

Gmail's compose link has to stay under 2,000 characters, so a long body is cut at a
word (with "…") until it fits. static/js/outreach.js does the same when the user edits
the email on the page.
"""

from urllib.parse import quote

GMAIL_COMPOSE = "https://mail.google.com/mail/?view=cm&fs=1"
MAX_URL_CHARS = 2000


def _q(value: str) -> str:
    return quote(value, safe="")


def gmail_url(to: str, subject: str, body: str) -> str:
    return f"{GMAIL_COMPOSE}&to={_q(to)}&su={_q(subject)}&body={_q(body)}"


def fit_gmail(to: str, subject: str, body: str) -> tuple[str, bool]:
    """The compose link, and whether the body had to be cut to fit."""
    url = gmail_url(to, subject, body)
    if len(url) < MAX_URL_CHARS:
        return url, False
    words = body.split(" ")
    low, high = 0, len(words)  # the longest prefix (in words) that fits
    while low < high:
        mid = (low + high + 1) // 2
        if len(gmail_url(to, subject, " ".join(words[:mid]).rstrip() + "…")) < MAX_URL_CHARS:
            low = mid
        else:
            high = mid - 1
    return gmail_url(to, subject, " ".join(words[:low]).rstrip() + "…"), True


def mailto_url(to: str, subject: str, body: str) -> str:
    return f"mailto:{_q(to)}?subject={_q(subject)}&body={_q(body)}"
