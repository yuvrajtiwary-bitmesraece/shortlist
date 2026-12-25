# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Whose key a paid call runs on (delta 2026-12-08).

Shortlist's own keys (Exa) pay while the user's free
daily share and Shortlist's monthly budget last. After that, a user who saved their own
key goes on with it, with no Shortlist limits: only their provider's. Without one, the
card offers to add it ("Add your free Exa key to keep going").

Gemini works the same way in the AI service (runs/trials.py): a saved key pays for every
run and reads the user's resume, and the web side's daily caps on reading jobs, reading
resumes and drafting answers lift with it.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse

from shortlist.common import ratelimit

from . import services
from .models import ApiCredential

SHORTLIST = "shortlist"
OWN = "own"
DAILY = "daily"  # the user's free share for today is used
MONTHLY = "monthly"  # Shortlist's budget for the month is used, or it has no key

# When a provider's used-up credit comes back: Exa's on the 1st.
_RESETS: dict[str, str] = {"exa": "%Y-%m"}


@dataclass(frozen=True)
class Turn:
    """The key for one paid call, and whose it is."""

    key: str = ""  # "" when there's none this time: see `why`
    whose: str = ""  # SHORTLIST or OWN
    counted: bool = False  # it used one of the user's free calls today
    why: str = ""  # DAILY or MONTHLY, when there's no key
    credential: ApiCredential | None = None

    @property
    def own(self) -> bool:
        return self.whose == OWN


def saved(user: Any, provider: str, now: datetime | None = None) -> ApiCredential | None:
    """The user's key for `provider` if it works: not refused, and not used up (or used
    up before its credit came back)."""
    credential = services.get(user, provider)
    if credential is None or credential.status == ApiCredential.Status.INVALID:
        return None
    return None if is_used_up(credential, now) else credential


def is_used_up(credential: ApiCredential, now: datetime | None = None) -> bool:
    """Whether its credit is used up and hasn't come back since."""
    if credential.status != ApiCredential.Status.QUOTA_EXHAUSTED:
        return False
    when, resets = credential.credits_checked_at, _RESETS.get(credential.provider)
    if when is None or resets is None:
        return True
    return when.strftime(resets) == (now or datetime.now(when.tzinfo)).strftime(resets)


def has_own(user: Any, provider: str) -> bool:
    return saved(user, provider) is not None


def turn(
    user: Any,
    provider: str,
    limit: ratelimit.Limit,
    *,
    shortlist_key: str,
    budget_left: bool,
    now: datetime,
) -> Turn:
    """Shortlist's key while the user's free share of `limit` and Shortlist's monthly
    budget last; then the user's own key; else none, and why. Counts the call against
    the free share only when Shortlist's key pays for it."""
    within = ratelimit.hit(user, limit, now)
    if within and shortlist_key and budget_left:
        return Turn(shortlist_key, SHORTLIST, counted=True)
    credential = saved(user, provider, now)
    if credential is not None:
        key = services.reveal(credential)
        if key:
            if credential.status == ApiCredential.Status.QUOTA_EXHAUSTED:
                # Its credit has come back (the 1st, or the next day): it's tried again.
                services.mark(credential, ApiCredential.Status.OK)
            if within:
                ratelimit.refund(user, limit, now)  # their own key paid: the share stays
            return Turn(key, OWN, credential=credential)
    return Turn(counted=within, why=MONTHLY if within else DAILY)


def give_back(user: Any, limit: ratelimit.Limit, used: Turn, now: datetime) -> None:
    """Nothing ran: the free call it counted goes back."""
    if used.counted:
        ratelimit.refund(user, limit, now)


def refused(credential: ApiCredential) -> None:
    """The provider refused the key: stop using it until it's added again."""
    services.mark(credential, ApiCredential.Status.INVALID)


def used_up(credential: ApiCredential, now: datetime) -> None:
    """The provider says the key's credit is used up: skip it until the credit comes
    back (Exa's on the 1st)."""
    services.mark(credential, ApiCredential.Status.QUOTA_EXHAUSTED)
    services.record_use(credential, credits_left=0, now=now)


def key_url(provider: str, back: str) -> str:
    """The key page for `provider`, coming back to `back` once the key is saved."""
    return f"{reverse('key_page', args=[provider])}?{urlencode({'next': back})}"
