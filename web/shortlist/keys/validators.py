"""The instant test on each key screen (spec 3.12 step 4), and what runs after a key is
added. Tests cost no credits."""

from dataclasses import dataclass

from shortlist.accounts.models import User
from shortlist.referrers import pdl
from shortlist.referrers import services as referrers

from .models import ApiCredential

PDL_REFUSED = (
    "PDL didn't accept this key. Copy the Active Key again from Account > API Keys "
    "and paste all of it."
)


@dataclass(frozen=True)
class Check:
    ok: bool
    message: str = ""
    credits_left: int | None = None


def check(provider: str, key: str) -> Check:
    if provider != ApiCredential.Provider.PDL:
        raise ValueError(f"no key test for {provider}")
    try:
        left = pdl.check_key(key)
    except pdl.PDLError as exc:
        return Check(False, PDL_REFUSED if exc.kind == pdl.INVALID else exc.message)
    return Check(True, credits_left=left)


def after_added(provider: str, user: User, key: str) -> None:
    if provider == ApiCredential.Provider.PDL:
        referrers.after_key_added(user, key)
