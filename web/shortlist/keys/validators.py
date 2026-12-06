"""The instant test on each key screen (spec 3.12 step 4), and what runs after a key is
added. Tests cost no credits: PDL's company cleaner, Hunter's account call and Gemini's
model list are free."""

from dataclasses import dataclass

from shortlist.accounts.models import User
from shortlist.emails import hunter
from shortlist.referrers import pdl
from shortlist.referrers import services as referrers

from . import gemini
from .models import ApiCredential

PDL_REFUSED = (
    "PDL didn't accept this key. Copy the Active Key again from Account > API Keys "
    "and paste all of it."
)
HUNTER_REFUSED = (
    "Hunter didn't accept this key. Copy it again from API keys in your Hunter dashboard "
    "and paste all of it."
)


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
    if provider == ApiCredential.Provider.HUNTER:
        try:
            left = hunter.credits_left(key)
        except hunter.HunterError as exc:
            return Check(False, HUNTER_REFUSED if exc.kind == hunter.INVALID else exc.message)
        return Check(True, credits_left=left)
    raise ValueError(f"no key test for {provider}")


def after_added(provider: str, user: User, key: str) -> None:
    if provider == ApiCredential.Provider.PDL:
        referrers.after_key_added(user, key)
