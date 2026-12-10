# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Who pays for a run, and what the job page says about it (spec 3.12, 8).

The AI service decides and enforces this when a run starts (`shortlist_ai/quota.py`):
- your own Gemini key: every run uses it, no trial is used;
- an admin (ADMIN_EMAILS): Shortlist's key, no trial limit, inside the daily budget;
- anyone else: a free trial run on Shortlist's key, inside the daily budget.

Web shows the same rules before the click, so the button and the message match what
the AI service would say.
"""

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db.models import Q, Sum

from shortlist.accounts.models import User
from shortlist.common import pacific
from shortlist.keys import services as key_services
from shortlist.keys.models import ApiCredential
from shortlist.profiles.services import get_profile

from .models import LlmUsageDaily, Run

# Enough left for one whole run (spec 3.12: about 10 calls; one embedding batch).
RUN_CALLS = 10
RUN_EMBEDS = 2

OWNER, OWN_KEY, TRIAL = Run.Billing.OWNER, Run.Billing.OWN_KEY, Run.Billing.TRIAL


@dataclass(frozen=True)
class Budget:
    llm_left: int
    embed_left: int
    reset: str  # "1:30 pm IST"

    @property
    def enough_for_a_run(self) -> bool:
        return self.llm_left >= RUN_CALLS and self.embed_left >= RUN_EMBEDS


@dataclass(frozen=True)
class Access:
    billing: str
    can_start: bool
    trials_left: int
    message: str
    needs_key: bool  # show "Add your free Gemini key"
    key_invalid: bool = False


def no_trials(total: int) -> str:
    runs = "run" if total == 1 else "runs"
    return (
        f"You've used your {total} free {runs}. Add your free Gemini key (2 minutes) to keep going."
    )


def budget_used(reset: str) -> str:
    return (
        "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again "
        f"after {reset}."
    )


KEY_INVALID = "Your Gemini key stopped working. Add it again (2 minutes) to keep going."


def app_budget(now: datetime) -> Budget:
    """What's left of Shortlist's own key today (Pacific day)."""
    embedding = Q(model__contains="embedding")
    rows = LlmUsageDaily.objects.filter(
        pacific_date=pacific.today(now), key_owner=LlmUsageDaily.APP
    ).aggregate(
        llm=Sum("requests", filter=~embedding, default=0),
        embed=Sum("requests", filter=embedding, default=0),
    )
    return Budget(
        llm_left=max(0, settings.APP_DAILY_LLM_BUDGET - int(rows["llm"])),
        embed_left=max(0, settings.APP_DAILY_EMBED_BUDGET - int(rows["embed"])),
        reset=pacific.reset_label(now),
    )


def access(user: User, now: datetime) -> Access:
    key = key_services.get(user, ApiCredential.Provider.GEMINI)
    trials = max(0, get_profile(user).trial_runs_left)
    if key is not None and key.status == ApiCredential.Status.OK:
        return Access(OWN_KEY, True, trials, "Runs use your own Gemini key.", needs_key=False)
    if key is not None and not user.is_staff:
        return Access(OWN_KEY, False, trials, KEY_INVALID, needs_key=True, key_invalid=True)
    billing = OWNER if user.is_staff else TRIAL
    if billing == TRIAL and trials == 0:
        return Access(TRIAL, False, 0, no_trials(settings.TRIAL_RUNS_PER_USER), needs_key=True)
    budget = app_budget(now)
    if not budget.enough_for_a_run:
        return Access(billing, False, trials, budget_used(budget.reset), needs_key=True)
    if billing == OWNER:
        return Access(OWNER, True, trials, "", needs_key=False)
    left = "1 free run left." if trials == 1 else f"{trials} free runs left."
    return Access(TRIAL, True, trials, left, needs_key=False)
