# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""/status (spec 3.18): staff only, and the numbers add up."""

from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import pacific
from shortlist.integrations.earlybird.models import ConsumerState, DeadLetter, PendingAlert
from shortlist.ops import provider_errors, status
from shortlist.ops.models import ProviderErrorDay
from shortlist.runs.models import LlmUsageDaily, Run, RunEvent
from shortlist.tasks.models import QStashDay, TaskRecord

from .test_jobs import add

pytestmark = pytest.mark.django_db

RUNNER_EMAIL = "riya.status@example.com"


@pytest.fixture
def staff(client: Client) -> Client:
    admin = User.objects.create_user("admin@example.com", is_staff=True)
    EmailAddress.objects.create(user=admin, email=admin.email, verified=True, primary=True)
    client.force_login(admin)  # Google verified the address
    return client


def run_waiting(user: User, seconds: float, status_: str = Run.Status.AWAITING_INPUT) -> Run:
    job = add(user).job
    run = Run.objects.create(
        user=user, job=job, billing=Run.Billing.TRIAL, status=status_, thread_id="t"
    )
    start = timezone.now() - timedelta(hours=1)
    Run.objects.filter(pk=run.pk).update(created_at=start)
    stop = RunEvent.objects.create(
        run=run, seq=1, type=RunEvent.Type.AWAITING_INPUT, message="Review your resume."
    )
    RunEvent.objects.filter(pk=stop.pk).update(created_at=start + timedelta(seconds=seconds))
    return run


def test_only_staff_see_it(client: Client) -> None:
    assert client.get("/status").status_code == 302  # to sign in
    client.force_login(User.objects.create_user("someone@example.com"))
    assert client.get("/status").status_code == 404


def test_the_numbers(staff: Client, settings: Any) -> None:
    now = timezone.now()
    day = pacific.today(now)
    LlmUsageDaily.objects.create(
        pacific_date=day, key_owner="app", model="gemini-3.5-flash-lite", requests=330
    )
    LlmUsageDaily.objects.create(
        pacific_date=day, key_owner="app", model="gemini-embedding-2", requests=90
    )
    runner = User.objects.create_user(RUNNER_EMAIL)
    LlmUsageDaily.objects.create(
        pacific_date=day, key_owner=str(runner.pk), model="gemini-3.5-flash-lite", requests=12
    )
    QStashDay.objects.create(day=now.date(), messages=40)
    ConsumerState.objects.create(name=ConsumerState.NAME, last_ok_at=now, lag=7)
    PendingAlert.objects.create(
        eb_alert_id="a1", earlybird_user_id=1, eb_posting_id="p1", score=80, received_at=now
    )
    DeadLetter.objects.create(topic="eb.jobs", partition=0, offset=41, error="not json", payload="")
    for seconds in (30, 40, 50, 60, 200):
        run_waiting(runner, seconds)
    run_waiting(runner, 10, Run.Status.FAILED)
    TaskRecord.objects.create(
        task_path="shortlist.tracker.followups.run_followups",
        status=TaskRecord.Status.FAILED,
        finished_at=now,
    )
    provider_errors.record("exa", "busy")
    provider_errors.record("exa", "busy")
    provider_errors.record("exa", "out_of_credits")

    meters = {m.label: m for m in status.usage(now)}
    assert meters["Gemini generation (Shortlist's key)"].used == 330
    assert meters["Gemini generation (Shortlist's key)"].tone == "warn"  # 330 of 400
    assert meters["Gemini embeddings (Shortlist's key)"].used == 90
    assert meters["QStash messages (UTC day)"].used == 40
    assert meters["Users' own Gemini keys"].used == 12

    runs = status.runs(now)
    assert runs.started == 6 and runs.finished == 6 and runs.failed == 1
    assert runs.failure_percent == pytest.approx(16.7)
    assert runs.p50_s == 40 and runs.p95_s == 200

    settings.EARLYBIRD_ENABLED = True
    settings.KAFKA_BOOTSTRAP_SERVERS = "kafka.example:9092"
    kafka = status.kafka(now)
    assert kafka.enabled and not kafka.stale and kafka.lag == 7
    assert kafka.pending_alerts == 1 and kafka.dead_letters == 1 and kafka.dead_letters_24h == 1

    assert status.tasks(now)["failed_24h"] == 1
    assert ProviderErrorDay.objects.get(provider="exa", kind="busy").count == 2
    assert status.provider_errors(now) == [
        {"provider": "Exa", "kind": "busy", "n": 2},
        {"provider": "Exa", "kind": "out of credits", "n": 1},
    ]

    response = staff.get("/status")
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    page = response.content.decode()
    for shown in ("330", "/ 400", "Near the limit", "16.7%", "40 s", "3 min 20 s", "not json"):
        assert shown in page, shown
    assert RUNNER_EMAIL not in page  # numbers only


def test_a_silent_consumer_is_flagged(settings: Any) -> None:
    now = timezone.now()
    ConsumerState.objects.create(name=ConsumerState.NAME, last_ok_at=now - timedelta(hours=2))
    settings.KAFKA_BOOTSTRAP_SERVERS = "kafka.example:9092"
    settings.EARLYBIRD_ENABLED = False
    assert not status.kafka(now).stale  # off: nothing to flag
    settings.EARLYBIRD_ENABLED = True
    assert status.kafka(now).stale


def test_old_error_counts_for_pdl_and_hunter_are_forgotten() -> None:
    from importlib import import_module

    from django.apps import apps

    for provider in ("exa", "pdl", "hunter"):
        provider_errors.record(provider, "busy")
    import_module("shortlist.ops.migrations.0002_forget_pdl_hunter_errors").forget(apps, None)
    assert list(ProviderErrorDay.objects.values_list("provider", flat=True)) == ["exa"]
