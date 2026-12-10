# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The instant test on each key screen (spec 3.12 step 4). Gemini's model list is free;
Exa has nothing free to ask, so its test is one "lite" search for one result ($0.004 of
the user's credit)."""

from dataclasses import dataclass

from shortlist.referrers import exa

from . import gemini
from .models import ApiCredential

EXA_REFUSED = "Exa didn't accept this key. Copy it again from API Keys and paste all of it."
EXA_USED_UP = (
    "Exa accepted the key, but its credit is used up for this month. It comes back on the "
    "1st; add the key then."
)
EXA_UNREACHABLE = "Exa didn't answer. Try again in a minute."

# Which answer under "If something goes wrong" (guides.Fix.anchor) a refusal opens.
GEMINI_FIXES = {
    gemini.INVALID: "key-refused",
    gemini.NO_FREE_TIER: "free-tier",
    gemini.VERIFY: "verify",
    gemini.BUSY: "busy",
    gemini.UNAVAILABLE: "busy",
}
EXA_FIXES = {exa.INVALID: "key-refused", exa.OUT_OF_CREDITS: "credit"}


@dataclass(frozen=True)
class Check:
    ok: bool
    message: str = ""
    fix: str = ""


def check(provider: str, key: str) -> Check:
    if provider == ApiCredential.Provider.GEMINI:
        try:
            gemini.check_key(key)
        except gemini.GeminiError as exc:
            return Check(False, exc.message, GEMINI_FIXES.get(exc.kind, ""))
        return Check(True)
    if provider == ApiCredential.Provider.EXA:
        try:
            exa.search(key, "software company", category=None, search_type="lite", num_results=1)
        except exa.ExaError as exc:
            message = {exa.INVALID: EXA_REFUSED, exa.OUT_OF_CREDITS: EXA_USED_UP}
            return Check(
                False, message.get(exc.kind, EXA_UNREACHABLE), EXA_FIXES.get(exc.kind, "busy")
            )
        return Check(True)
    raise ValueError(f"no key test for {provider}")
