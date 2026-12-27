# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tracker and background work without a database: follow-up dates (spec 9: day
5/7/14/21), QStash signature checks (test vectors), what may run as a task, the
schedules, and the stats arithmetic."""

import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import respx
from django.core.management import CommandError, call_command
from django.tasks.base import TaskResultStatus
from django.test import RequestFactory, override_settings

from shortlist.jobs.models import Job
from shortlist.tasks import backends, qstash, runner
from shortlist.tasks.models import TaskRecord
from shortlist.tasks.schedules import SCHEDULES
from shortlist.tracker import plan, views
from shortlist.tracker.models import Application
from shortlist.tracker.stats import Row, is_callback

from ..qstash_sign import BASE, NEXT_KEY, SETTINGS, signature

IST = plan.IST


def ist(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


# --- Follow-up days ---


def test_the_default_days() -> None:
    assert plan.days_of(None) == {"check": 5, "followup1": 7, "followup2": 14, "close": 21}


def test_the_users_own_days() -> None:
    mine = {"check": 3, "followup1": 6, "followup2": 10, "close": 30}
    assert plan.days_of(mine) == mine


@pytest.mark.parametrize(
    "raw",
    [
        {"check": 5, "followup1": 7, "followup2": 14},  # one missing
        {"check": 0, "followup1": 7, "followup2": 14, "close": 21},
        {"check": 5, "followup1": 7, "followup2": 14, "close": 61},
        {"check": 7, "followup1": 7, "followup2": 14, "close": 21},  # not increasing
        {"check": True, "followup1": 7, "followup2": 14, "close": 21},
        {"check": "5", "followup1": 7, "followup2": 14, "close": 21},
        "5,7,14,21",
    ],
)
def test_odd_days_fall_back_to_the_defaults(raw: object) -> None:
    assert plan.days_of(raw) == plan.DEFAULT_DAYS


def test_the_plan_runs_day_5_7_14_21_in_ist_days() -> None:
    applied = ist(2026, 12, 1, 23, 30)  # late evening IST: still 1 December
    days = plan.days_of(None)
    steps = [plan.first(applied, days)]
    while (step := plan.after(steps[-1].action, applied, days)) is not None:
        steps.append(step)
    assert [s.action for s in steps] == ["check", "followup1", "followup2", "close"]
    assert [s.at for s in steps] == [
        ist(2026, 12, 6),
        ist(2026, 12, 8),
        ist(2026, 12, 15),
        ist(2026, 12, 22),
    ]
    # The 10:15 IST task on day 5 is after the check is due; the evening before isn't.
    assert steps[0].at <= ist(2026, 12, 6, 10, 15)
    assert steps[0].at > ist(2026, 12, 5, 23, 59)


def test_an_application_at_utc_evening_is_the_next_ist_day() -> None:
    applied = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)  # 00:30 IST on 2 December
    assert plan.first(applied, plan.days_of(None)).at == ist(2026, 12, 7)
    assert plan.day_number(applied, ist(2026, 12, 7, 10, 15)) == 5


# --- QStash signatures (spec 9: test vectors) ---

URL = BASE + "/internal/tasks/run"
BODY = b'{"result_id": "0193a0b4-7a51-7cc0-8000-000000000001"}'


def signed(body: bytes = BODY, path: str = "/internal/tasks/run", **kwargs: Any) -> Any:
    sig = kwargs.pop("sig", None)
    if sig is None:
        sig = signature(BASE + path, body, **kwargs)
    headers = {"Upstash-Signature": sig} if sig else {}
    return RequestFactory().post(path, data=body, content_type="application/json", headers=headers)


@override_settings(**SETTINGS)
def test_a_good_signature_passes() -> None:
    assert qstash.verify(signed())


@override_settings(**SETTINGS)
def test_the_next_key_passes_too() -> None:
    """After Upstash rotates keys, messages signed with the next key must still pass."""
    assert qstash.verify(signed(key=NEXT_KEY))


@override_settings(**SETTINGS)
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"key": "sig_someone_else_key_not_real_0000000"}, "another key"),
        ({"sub": BASE + "/internal/schedules/maintenance"}, "signed for another URL"),
        ({"expires_in": -60}, "expired"),
        ({"iss": "Someone"}, "another issuer"),
        ({"sig": ""}, "no signature"),
        ({"sig": "not-a-jwt"}, "garbage"),
    ],
)
def test_a_bad_signature_fails(change: dict[str, Any], why: str) -> None:
    assert not qstash.verify(signed(**change)), why


@override_settings(**SETTINGS)
def test_a_changed_body_fails() -> None:
    sig = signature(URL, BODY)
    request = RequestFactory().post(
        "/internal/tasks/run",
        data=b'{"result_id": "someone-elses"}',
        content_type="application/json",
        headers={"Upstash-Signature": sig},
    )
    assert not qstash.verify(request)


@override_settings(**{**SETTINGS, "QSTASH_CURRENT_SIGNING_KEY": "", "QSTASH_NEXT_SIGNING_KEY": ""})
def test_without_keys_nothing_passes() -> None:
    """Internal endpoints fail closed when the keys aren't configured."""
    assert not qstash.verify(signed())


# --- What may run as a task ---


def test_only_shortlist_tasks_run() -> None:
    assert runner.resolve("shortlist.tracker.tasks.daily_followups") is not None
    assert runner.resolve("shortlist.tasks.maintenance.maintenance") is not None
    assert runner.resolve("os.system") is None
    assert runner.resolve("shortlist.tracker.followups.run_due") is None  # not a Task
    assert runner.resolve("shortlist.nothing.here") is None


def test_a_row_reads_back_as_a_django_result() -> None:
    record = TaskRecord(
        task_path="shortlist.tasks.maintenance.maintenance",
        status=TaskRecord.Status.FAILED,
        attempts=2,
        error="builtins.RuntimeError",
        enqueued_at=datetime(2026, 12, 7, tzinfo=UTC),
    )
    task = runner.resolve(record.task_path)
    assert task is not None
    result = backends.to_result(record, task, "default")
    assert result.status == TaskResultStatus.FAILED
    assert result.attempts == 2 and result.id == str(record.pk)
    assert result.errors[0].exception_class is RuntimeError


# --- Schedules ---


def test_the_schedules() -> None:
    # Spec 3.13 (the consumer's only while EarlyBird is on), and the reminders after the
    # follow-up pass (delta 2026-12-09).
    assert set(SCHEDULES) == {
        "consume_earlybird",
        "daily_followups",
        "daily_reminders",
        "maintenance",
    }
    assert SCHEDULES["daily_followups"].cron == "CRON_TZ=Asia/Kolkata 15 10 * * *"
    assert SCHEDULES["daily_reminders"].cron == "CRON_TZ=Asia/Kolkata 0 11 * * *"
    assert SCHEDULES["maintenance"].cron == "CRON_TZ=Asia/Kolkata 45 3 * * *"
    assert SCHEDULES["daily_followups"].schedule_id == "shortlist-daily-followups"
    for s in SCHEDULES.values():
        assert runner.resolve(s.task_path) is not None


@override_settings(**SETTINGS)
def test_setup_schedules_dry_run_sends_nothing() -> None:
    out = StringIO()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.route(host="qstash.upstash.io")
        call_command("setup_schedules", "--dry-run", stdout=out)
    assert not route.called
    assert f"{BASE}/internal/schedules/daily_followups" in out.getvalue()


@override_settings(**{**SETTINGS, "QSTASH_TOKEN": ""})
def test_setup_schedules_needs_the_token() -> None:
    with pytest.raises(CommandError, match="QSTASH_TOKEN"):
        call_command("setup_schedules", stdout=StringIO())


@override_settings(**{**SETTINGS, "WEB_BASE_URL": "http://localhost:8000"})
def test_setup_schedules_needs_a_public_url() -> None:
    with pytest.raises(CommandError, match="https"):
        call_command("setup_schedules", stdout=StringIO())


@override_settings(**SETTINGS)
def test_setup_schedules_creates_each_with_its_fixed_id() -> None:
    def listed(_request: httpx.Request) -> httpx.Response:
        rows = [
            {"scheduleId": sid, "destination": "x", "cron": "* * * * *", "createdAt": 1,
             "method": "POST", "retries": 3}
            for sid in ("shortlist-daily-followups", "shortlist-old-thing", "earlybird-poll")
        ]  # fmt: skip
        return httpx.Response(200, json=rows)

    out = StringIO()
    with respx.mock() as mock:
        create = mock.post(url__startswith="https://qstash.upstash.io/v2/schedules/").respond(
            json={"scheduleId": "ok"}
        )
        mock.get("https://qstash.upstash.io/v2/schedules").mock(side_effect=listed)
        call_command("setup_schedules", stdout=out)
    assert create.call_count == 3
    sent = {c.request.headers["Upstash-Schedule-Id"]: c.request for c in create.calls}
    first = sent["shortlist-daily-followups"]
    assert first.headers["Upstash-Cron"] == "CRON_TZ=Asia/Kolkata 15 10 * * *"
    assert first.headers["Upstash-Retries"] == "3"
    assert str(first.url).endswith("/v2/schedules/" + BASE + "/internal/schedules/daily_followups")
    assert first.headers["Authorization"] == "Bearer qstash-test-token-not-real"
    # Another app's schedule is left alone; an old one of ours is pointed out.
    assert "shortlist-old-thing" in out.getvalue() and "earlybird-poll" not in out.getvalue()


# --- Stats arithmetic ---


def test_a_rate_and_a_small_sample() -> None:
    row = Row("email", "Emailed someone", 8, 2)
    assert (row.rate, row.percent, row.small_sample) == (0.25, 25, True)
    assert Row("all", "All", 20, 1).small_sample is False
    assert Row("referral", "Referral", 0, 0).percent is None


def test_what_counts_as_a_callback() -> None:
    assert is_callback("interview", None) and is_callback("offer", None)
    assert is_callback("rejected", datetime(2026, 12, 7, tzinfo=UTC))  # replied, then rejected
    assert not is_callback("no_response", None)


def test_publish_carries_only_the_row_id() -> None:
    record = TaskRecord(task_path="shortlist.tasks.maintenance.maintenance", kwargs={"x": 1})
    with (
        override_settings(**SETTINGS),
        respx.mock() as mock,
        patch.object(backends, "TaskRecord") as rows,
    ):
        route = mock.post(url__startswith="https://qstash.upstash.io/v2/publish/").respond(
            json={"messageId": "msg_123"}
        )
        backends.publish(record)
    request = route.calls.last.request
    assert json.loads(request.content) == {"result_id": str(record.pk)}  # never the kwargs
    assert request.headers["Upstash-Deduplication-Id"] == str(record.pk)
    assert request.headers["Upstash-Retries"] == "3"
    assert "Upstash-Delay" not in request.headers
    assert str(request.url).endswith("/v2/publish/" + URL)
    rows.objects.filter.assert_called_once_with(pk=record.pk)
    rows.objects.filter.return_value.update.assert_called_once_with(qstash_message_id="msg_123")


def test_a_task_due_later_is_delayed() -> None:
    record = TaskRecord(
        task_path="shortlist.tasks.maintenance.maintenance",
        run_after=datetime.now(UTC) + timedelta(hours=2),
    )
    with (
        override_settings(**SETTINGS),
        respx.mock() as mock,
        patch.object(backends, "TaskRecord"),
    ):
        route = mock.post(url__startswith="https://qstash.upstash.io/v2/publish/").respond(
            json={"messageId": "msg_9"}
        )
        backends.publish(record)
    delay = route.calls.last.request.headers["Upstash-Delay"]
    assert delay.endswith("s") and 7100 <= int(delay[:-1]) <= 7200


@override_settings(**SETTINGS, EARLYBIRD_ENABLED=True)
def test_with_earlybird_on_the_consumer_schedule_is_created_without_retries() -> None:
    out = StringIO()
    with respx.mock() as mock:
        create = mock.post(url__startswith="https://qstash.upstash.io/v2/schedules/").respond(
            json={"scheduleId": "ok"}
        )
        mock.get("https://qstash.upstash.io/v2/schedules").respond(json=[])
        call_command("setup_schedules", stdout=out)
    sent = {c.request.headers["Upstash-Schedule-Id"]: c.request for c in create.calls}
    assert set(sent) == {
        "shortlist-consume-earlybird",
        "shortlist-daily-followups",
        "shortlist-daily-reminders",
        "shortlist-maintenance",
    }
    consumer = sent["shortlist-consume-earlybird"]
    assert consumer.headers["Upstash-Cron"] == "CRON_TZ=Asia/Kolkata */15 * * * *"
    assert consumer.headers["Upstash-Retries"] == "0"
    assert str(consumer.url).endswith(BASE + "/internal/schedules/consume_earlybird")


@override_settings(**SETTINGS)
def test_with_earlybird_off_its_schedule_is_skipped_and_explained() -> None:
    out = StringIO()
    call_command("setup_schedules", "--dry-run", stdout=out)
    assert "shortlist-consume-earlybird: skipped, EARLYBIRD_ENABLED is off" in out.getvalue()


@pytest.mark.parametrize(
    ("channels", "action", "said"),
    [
        (["cold_apply", "email"], "followup2", "On Fri 25 Dec, your last follow-up will be ready."),
        (["referral"], "followup1", "On Fri 18 Dec, your first follow-up will be ready."),
        # Applied on their site only: nobody to write to, so the next thing is day 21.
        (
            ["cold_apply"],
            "followup2",
            "On Fri 1 Jan, if there's no reply, it's marked “No response”.",
        ),
        (["cold_apply"], "check", "On Wed 16 Dec, we'll ask whether AiPrise replied."),
    ],
)
def test_a_follow_up_is_promised_only_when_someone_can_get_it(
    channels: list[str], action: str, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Who can get one is read from the database: tests/integration/test_tracker.py.
    reached = {"email", "referral"} & set(channels)
    monkeypatch.setattr(views.followups, "targets", lambda application: list(reached))
    applied = datetime(2026, 12, 11, 15, tzinfo=plan.IST)
    application = Application(
        job=Job(title="Software Engineer", company="AiPrise"),
        channels=channels,
        applied_at=applied,
        next_action=action,
        next_action_at=plan.due(applied, plan.DEFAULT_DAYS[action]),
    )
    assert views.next_step(application, plan.DEFAULT_DAYS, now=applied) == said


def test_a_step_already_due_names_no_day_that_has_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(views.followups, "targets", lambda application: ["email"])
    applied = datetime(2026, 12, 11, 15, tzinfo=plan.IST)
    application = Application(
        job=Job(title="Software Engineer", company="AiPrise"),
        channels=["email"],
        applied_at=applied,
        next_action="followup1",
        next_action_at=plan.due(applied, 7),
    )
    # The AI service was down on the 18th: the next daily pass writes it.
    now = datetime(2026, 12, 19, 9, tzinfo=plan.IST)
    said = views.next_step(application, plan.DEFAULT_DAYS, now=now)
    assert said == "Within a day, your first follow-up will be ready."
