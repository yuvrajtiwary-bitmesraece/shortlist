"""The instant test on each key screen (spec 3.12 step 4), and what runs after a key is
added. PDL's company cleaner and Gemini's model list are free; Exa has nothing free to
ask, so its test is one "lite" search for one result ($0.004 of the user's credit)."""

from dataclasses import dataclass

from shortlist.accounts.models import User
from shortlist.referrers import exa, pdl
from shortlist.referrers import services as referrers

from . import gemini
from .models import ApiCredential

PDL_REFUSED = (
    "PDL didn't accept this key. Copy the Active Key again from Account > API Keys "
    "and paste all of it."
)
EXA_REFUSED = "Exa didn't accept this key. Copy it again from API Keys and paste all of it."
EXA_USED_UP = (
    "Exa accepted the key, but its credit is used up for this month. It comes back on the "
    "1st; add the key then."
)
EXA_UNREACHABLE = "Exa didn't answer. Try again in a minute."


@dataclass(frozen=True)
class Check:
    ok: bool
    message: str = ""
    credits_left: int | None = None


def check(provider: str, key: str) -> Check:
    if provider == ApiCredential.Provider.GEMINI:
        try:
            gemini.check_key(key)
        except gemini.GeminiError as exc:
            return Check(False, exc.message)
        return Check(True)
    if provider == ApiCredential.Provider.PDL:
        try:
            left = pdl.check_key(key)
        except pdl.PDLError as exc:
            return Check(False, PDL_REFUSED if exc.kind == pdl.INVALID else exc.message)
        return Check(True, credits_left=left)
    if provider == ApiCredential.Provider.EXA:
        try:
            exa.search(key, "software company", category=None, search_type="lite", num_results=1)
        except exa.ExaError as exc:
            message = {exa.INVALID: EXA_REFUSED, exa.OUT_OF_CREDITS: EXA_USED_UP}
            return Check(False, message.get(exc.kind, EXA_UNREACHABLE))
        return Check(True)
    raise ValueError(f"no key test for {provider}")


def after_added(provider: str, user: User, key: str) -> None:
    if provider == ApiCredential.Provider.PDL:
        referrers.after_key_added(user, key)
