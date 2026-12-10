# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Message templates for the Settings page (spec 3.8, Appendix C).

The AI service fills the templates; web only stores and checks them. Both services
ship the same default_templates.json (a test keeps the copies equal), because each
deploys on its own and neither should call the other just to read defaults.

Stored per user in `profiles.templates`: only the templates the user changed, so a
better default reaches everyone who kept the old one.
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

KINDS = (
    "connection_note",
    "referral_request",
    "cold_email_subject",
    "cold_email_body",
    "followup",
)
COMMON = (
    "first_name",
    "company",
    "role",
    "location",
    "job_id",
    "job_link",
    "resume_link",
    "brief",
    "my_name",
)
ALLOWED: dict[str, tuple[str, ...]] = {kind: COMMON for kind in KINDS}
ALLOWED["cold_email_body"] = (*COMMON, "linkedin", "github", "why_me_line")

MAX_TEMPLATE_CHARS = 2000
MAX_SUBJECT_CHARS = 200
NOTE_LIMIT = 200
NOTE_LIMIT_PREMIUM = 300

_BRACED = re.compile(r"\{([^{}]*)\}")


@dataclass(frozen=True)
class Field:
    kind: str
    label: str
    help: str
    rows: int
    max_chars: int


FIELDS = (
    Field(
        "connection_note",
        "LinkedIn connection note",
        "Free LinkedIn allows 200 characters (300 with Premium). A longer note is "
        "shortened: the location goes first, then your brief, then the role.",
        3,
        MAX_TEMPLATE_CHARS,
    ),
    Field(
        "referral_request",
        "Referral request",
        "Send this once they accept your request. With no job ID, “(Job ID: …)” is left out.",
        7,
        MAX_TEMPLATE_CHARS,
    ),
    Field("cold_email_subject", "Cold email subject", "", 1, MAX_SUBJECT_CHARS),
    Field(
        "cold_email_body",
        "Cold email",
        "At most 120 words. {why_me_line} is one line on why you fit, from your proven "
        "evidence; we leave it out if we can't back it up.",
        12,
        MAX_TEMPLATE_CHARS,
    ),
    Field("followup", "Follow-up", "For a follow-up after a week or so.", 3, MAX_TEMPLATE_CHARS),
)


@cache
def defaults() -> dict[str, str]:
    raw = (Path(__file__).parent / "default_templates.json").read_text(encoding="utf-8")
    loaded: dict[str, str] = json.loads(raw)
    return loaded


def effective(stored: Any) -> dict[str, str]:
    """The user's templates, with the defaults for any they haven't changed."""
    out = dict(defaults())
    if isinstance(stored, dict):
        for kind in KINDS:
            value = stored.get(kind)
            if isinstance(value, str) and value.strip():
                out[kind] = value
    return out


def to_store(values: dict[str, str]) -> dict[str, str]:
    """Only what differs from the defaults is stored."""
    base = defaults()
    return {
        kind: value
        for kind, value in values.items()
        if kind in base and value.strip() and value.strip() != base[kind].strip()
    }


def placeholder_errors(kind: str, text: str) -> list[str]:
    allowed = ALLOWED[kind]
    unknown = []
    for name in _BRACED.findall(text):
        if name not in allowed and name not in unknown:
            unknown.append(name)
    if not unknown:
        if text.count("{") != text.count("}"):
            return ["A { or } is missing its pair."]
        return []
    names = ", ".join("{" + n + "}" for n in unknown)
    usable = ", ".join("{" + n + "}" for n in allowed)
    return [f"We don't know {names}. You can use: {usable}."]
