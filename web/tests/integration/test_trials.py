# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Trials, today's budget and the user's own Gemini key, as the job page shows them
(spec 3.12). The AI service enforces the same rules when a run starts
(ai/tests/test_runs_db.py); this checks the page says the same before the click.
Needs Postgres (CI)."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import respx
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import pacific
from shortlist.keys import gemini, services
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.profiles.services import get_profile
from shortlist.runs import trials
from shortlist.runs.models import LlmUsageDaily

from .test_jobs import add, evidence

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "gemini"
MODELS = "https://generativelanguage.googleapis.com/v1beta/models"
KEY = "AIzaSyTestKeyNotReal000000000000000wxyz"


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.trials@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def spend(requests: int, model: str = "gemini-3.5-flash-lite") -> None:
    """Shortlist's key has made `requests` calls today."""
    LlmUsageDaily.objects.create(
        pacific_date=pacific.today(timezone.now()),
        key_owner=LlmUsageDaily.APP,
        model=model,
        requests=requests,
    )


def set_trials(user: User, left: int) -> None:
    profile = get_profile(user)
    profile.trial_runs_left = left
    profile.save(update_fields=["trial_runs_left"])


def key(user: User, status: str = ApiCredential.Status.OK) -> None:
    services.save(user, "gemini", KEY, now=timezone.now())
    ApiCredential.objects.filter(user=user).update(status=status)


def test_a_new_account_has_two_free_runs(user: User) -> None:
    access = trials.access(user, timezone.now())
    assert (access.billing, access.can_start, access.trials_left) == ("trial", True, 2)
    assert access.message == "2 free runs left." and not access.needs_key
    set_trials(user, 1)
    assert trials.access(user, timezone.now()).message == "1 free run left."


def test_after_two_runs_it_asks_for_a_key(user: User) -> None:
    set_trials(user, 0)
    access = trials.access(user, timezone.now())
    assert not access.can_start and access.needs_key
    assert access.message == trials.no_trials(2)


def test_when_todays_budget_is_used_up_it_says_when_it_resets(user: User) -> None:
    spend(391)  # 9 left: less than one run
    spend(900, "gemini-embedding-2")  # embeddings are counted apart
    access = trials.access(user, timezone.now())
    assert not access.can_start and access.needs_key
    assert access.message == trials.budget_used(pacific.reset_label(timezone.now()))
    assert trials.app_budget(timezone.now()).llm_left == 9


def test_running_out_of_embeddings_stops_no_run(user: User) -> None:
    spend(1000, "gemini-embedding-2")  # runs match lines by their words then
    assert trials.access(user, timezone.now()).can_start


def test_yesterdays_usage_and_own_key_usage_dont_count(user: User) -> None:
    LlmUsageDaily.objects.create(
        pacific_date=pacific.today(timezone.now()) - timedelta(days=1),
        key_owner=LlmUsageDaily.APP,
        model="gemini-3.5-flash-lite",
        requests=400,
    )
    LlmUsageDaily.objects.create(
        pacific_date=pacific.today(timezone.now()),
        key_owner=str(user.pk),
        model="gemini-3.5-flash-lite",
        requests=400,
    )
    assert trials.access(user, timezone.now()).can_start


def test_admins_have_no_trial_limit_but_share_the_budget() -> None:
    admin = User.objects.create_user("owner.trials@example.com", is_staff=True)
    set_trials(admin, 0)
    access = trials.access(admin, timezone.now())
    assert (access.billing, access.can_start, access.message) == ("owner", True, "")
    spend(400)
    assert not trials.access(admin, timezone.now()).can_start


def test_with_a_working_key_every_run_uses_it(user: User) -> None:
    set_trials(user, 0)
    spend(400)  # Shortlist's budget doesn't matter
    key(user)
    access = trials.access(user, timezone.now())
    assert (access.billing, access.can_start, access.needs_key) == ("own_key", True, False)
    assert access.message == "Runs use your own Gemini key."


def test_a_key_that_stopped_working_is_asked_for_again(user: User) -> None:
    key(user, ApiCredential.Status.INVALID)
    access = trials.access(user, timezone.now())
    assert not access.can_start and access.needs_key and access.key_invalid
    assert access.message == trials.KEY_INVALID


def _job_page(signed_in: Client, user: User) -> str:
    evidence(user, "Built a Django REST API used by 2,000 people")
    job = add(user).job
    return signed_in.get(f"/jobs/{job.pk}").content.decode()


def _start_button(page: str) -> str:
    """The start button's attributes."""
    return page.split('data-action="start"', 1)[1].split(">", 1)[0]


def test_the_job_page_shows_the_free_runs_left(signed_in: Client, user: User) -> None:
    page = _job_page(signed_in, user)
    assert "2 free runs left." in page
    assert "hidden" not in _start_button(page)
    assert "Add your free Gemini key (2 minutes)" not in page
    assert 'data-key-url="/keys/gemini?next=%2Fjobs%2F' in page


def test_the_job_page_offers_the_key_when_runs_run_out(signed_in: Client, user: User) -> None:
    set_trials(user, 0)
    page = _job_page(signed_in, user)
    assert "You&#x27;ve used your 2 free runs." in page
    assert "Add your free Gemini key (2 minutes)</a>" in page
    # The Gemini key, not the Exa key the referrer card links to further down.
    assert '<a href="/keys/gemini?next=%2Fjobs%2F' in page
    assert "hidden" in _start_button(page)


def test_the_gemini_key_screen_has_the_four_steps(signed_in: Client) -> None:
    page = signed_in.get("/keys/gemini").content.decode()
    for text in (
        "Your Gemini key",
        "Open Google AI Studio ↗",
        "https://aistudio.google.com/apikey",
        "Sign in to Google AI Studio",
        '<span class="ui-label">Default Gemini Project</span>',
        '<span class="ui-label">Free tier</span>',
        "Paste it here",
        "We test it",
        "If something goes wrong",
        "AI Studio says the free tier isn&#x27;t available for my project.",
        'href="https://aistudio.google.com/docs/troubleshooting#free-tier-unavailable"',
        'href="https://aistudio.google.com/docs/verification#verify-project"',
    ):
        assert text in page, text
    # Both links go to the same page, so there's one button, not two.
    assert "Signed up already?" not in page and "<img" not in page
    settings_page = signed_in.get("/settings").content.decode()
    assert "Gemini" in settings_page and "/keys/gemini" in settings_page


@respx.mock
def test_a_working_gemini_key_is_saved_and_runs_go_on(signed_in: Client, user: User) -> None:
    set_trials(user, 0)
    respx.get(MODELS).respond(200, json={"models": [{"name": "models/gemini-3.5-flash-lite"}]})
    job = add(user).job
    response = signed_in.post(f"/keys/gemini?next=/jobs/{job.pk}", {"key": KEY})
    assert response.status_code == 302 and response["Location"] == f"/jobs/{job.pk}"
    credential = ApiCredential.objects.get(user=user, provider="gemini")
    assert credential.status == "ok" and credential.last4 == "wxyz"
    assert KEY not in credential.ciphertext
    assert SecurityEvent.objects.filter(user=user, type="key_added").exists()
    assert trials.access(user, timezone.now()).billing == "own_key"


@respx.mock
def test_a_key_google_refuses_is_not_saved(signed_in: Client, user: User) -> None:
    body: Any = json.loads((FIXTURES / "error_400_key_invalid.json").read_text("utf-8"))
    respx.get(MODELS).respond(400, json=body)
    page = signed_in.post("/keys/gemini", {"key": KEY}).content.decode()
    assert "Google didn&#x27;t accept this key." in page
    assert gemini.REFUSED.startswith("Google didn't accept this key.")
    assert 'id="fix-key-refused" open>' in page  # how to restrict an old key, unfolded
    assert not ApiCredential.objects.filter(user=user).exists()
