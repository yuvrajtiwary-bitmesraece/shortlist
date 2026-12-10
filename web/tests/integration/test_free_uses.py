# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Free use outlasts a deleted account (security audit finding 4, delta 2026-12-09):
"Delete everything" and signing up again doesn't hand out new free runs or a new day of
free searches."""

from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from shortlist.accounts import free_uses
from shortlist.accounts.models import FreeUse, User
from shortlist.common import ratelimit
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.runs.models import FitReport, Run
from shortlist.tasks.maintenance import maintenance

from .test_jobs import add

pytestmark = pytest.mark.django_db

EMAIL = "asha.free@example.com"


def _with_runs_left(user: User, left: int) -> Profile:
    profile = get_profile(user)
    profile.trial_runs_left = left
    profile.save(update_fields=["trial_runs_left"])
    return profile


def _delete(client: Client, user: User) -> None:
    client.force_login(user)
    response = client.post("/privacy/delete", {"confirm": "delete"})
    assert response.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()


def test_signing_up_again_carries_on_where_the_deleted_account_left_off(
    client: Client,
) -> None:
    user = User.objects.create_user(EMAIL)
    _with_runs_left(user, 0)
    for _ in range(3):
        assert ratelimit.hit(user, ratelimit.EXA_PEOPLE)
    _delete(client, user)

    row = FreeUse.objects.get()
    assert row.email_hash == free_uses.fingerprint(EMAIL)
    assert "asha" not in row.email_hash and EMAIL not in str(row.counters)
    assert row.trial_runs_left == 0
    assert [bucket for bucket, _, _ in row.counters] == ["referrer_exa"]

    again = User.objects.create_user(EMAIL)
    assert get_profile(again).trial_runs_left == 0
    assert ratelimit.left(again, ratelimit.EXA_PEOPLE) == 2
    assert not FreeUse.objects.exists()  # used once, then deleted


def test_gmail_dots_and_tags_are_the_same_account(client: Client) -> None:
    user = User.objects.create_user("a.sha.free@gmail.com")
    _with_runs_left(user, 1)
    _delete(client, user)
    again = User.objects.create_user("ashafree+jobs@googlemail.com")
    assert get_profile(again).trial_runs_left == 1


def test_nothing_used_keeps_nothing_and_other_emails_start_fresh(
    client: Client, settings: Any
) -> None:
    unused = User.objects.create_user("bob.free@example.com")
    get_profile(unused)
    _delete(client, unused)
    assert not FreeUse.objects.exists()

    used = User.objects.create_user(EMAIL)
    _with_runs_left(used, 0)
    _delete(client, used)
    someone_else = User.objects.create_user("carol.free@example.com")
    assert get_profile(someone_else).trial_runs_left == settings.TRIAL_RUNS_PER_USER
    assert FreeUse.objects.count() == 1


def test_a_free_run_held_without_its_fit_report_goes_back(client: Client) -> None:
    """As when one job is deleted: the fit report is what a free run pays for."""
    user = User.objects.create_user(EMAIL)
    _with_runs_left(user, 0)
    user_job = add(user)
    Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.TRIAL, status=Run.Status.AWAITING_INPUT,
        thread_id="held", trial_reserved=True,
    )  # fmt: skip
    reported = Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.TRIAL, status=Run.Status.AWAITING_INPUT,
        thread_id="reported", trial_reserved=True,
    )  # fmt: skip
    FitReport.objects.create(run=reported, score=30, recommendation=FitReport.Recommendation.SKIP)
    _delete(client, user)
    again = User.objects.create_user(EMAIL)
    assert get_profile(again).trial_runs_left == 1


def test_admins_and_the_demo_keep_nothing() -> None:
    """Neither has limits to carry."""
    admin = User.objects.create_user(EMAIL, is_staff=True)
    _with_runs_left(admin, 0)
    free_uses.remember(admin, timezone.now())
    demo = User.objects.create_user("demo.free@example.com")
    profile = _with_runs_left(demo, 0)
    Profile.objects.filter(pk=profile.pk).update(is_demo=True)
    free_uses.remember(demo, timezone.now())
    assert not FreeUse.objects.exists()


def test_a_row_with_only_that_days_counts_goes_after_two_days(settings: Any) -> None:
    FreeUse.objects.create(
        email_hash="a" * 64,
        trial_runs_left=settings.TRIAL_RUNS_PER_USER,
        counters=[["referrer_exa", "2026-12-01T00:00:00+00:00", 5]],
    )
    FreeUse.objects.create(email_hash="b" * 64, trial_runs_left=0)
    FreeUse.objects.update(updated_at=timezone.now() - timedelta(days=3))
    assert maintenance.call()["free_uses"] == 1
    assert list(FreeUse.objects.values_list("email_hash", flat=True)) == ["b" * 64]
