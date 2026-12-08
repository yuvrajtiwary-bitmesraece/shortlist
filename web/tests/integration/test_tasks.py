"""Background work on QStash (spec 3.13): Django Tasks enqueued as `task_results` rows
and published after commit, the signed internal endpoints QStash calls (idempotent,
with the right reply codes), the daily message count and its warning, and the nightly
clean-up. QStash is mocked with respx; requests are signed with test keys. Needs
Postgres (CI)."""

import json
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
import respx
from django.tasks import task_backends
from django.tasks.base import TaskResultStatus
from django.tasks.exceptions import InvalidTask
from django.test import Client, override_settings
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common.models import RateCounter
from shortlist.emails.models import CompanyMail, EmailContact, MailForm
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers.models import ReferrerCandidate
from shortlist.runs.models import LlmUsageDaily, Run, RunEvent
from shortlist.tasks import qstash
from shortlist.tasks.maintenance import maintenance
from shortlist.tasks.models import QStashDay, TaskRecord
from shortlist.tracker import services
from shortlist.tracker.models import Notification

from ..qstash_sign import BASE, SETTINGS, signature
from .test_tracker import contact, job_for, person

pytestmark = pytest.mark.django_db

QSTASH_TASKS = {"default": {"BACKEND": "shortlist.tasks.backends.QStashBackend"}}
PUBLISH = "https://qstash.upstash.io/v2/publish/"
RUN = "/internal/tasks/run"
MAINTENANCE = "shortlist.tasks.maintenance.maintenance"


@pytest.fixture
def on_qstash() -> Any:
    with override_settings(TASKS=QSTASH_TASKS, **SETTINGS):
        yield


@pytest.fixture
def signed_keys() -> Any:
    with override_settings(**SETTINGS):
        yield


def deliver(client: Client, path: str, body: bytes, *, sign: bool = True) -> Any:
    headers = {"Upstash-Signature": signature(BASE + path, body)} if sign else {}
    return client.post(path, data=body, content_type="application/json", headers=headers)


def row(path: str = MAINTENANCE, **fields: Any) -> TaskRecord:
    return TaskRecord.objects.create(task_path=path, **fields)


def body_for(record: TaskRecord) -> bytes:
    return json.dumps({"result_id": str(record.pk)}).encode()


# --- Enqueueing ---


def test_enqueue_stores_a_row_and_publishes_after_commit(
    on_qstash: None, django_capture_on_commit_callbacks: Any
) -> None:
    with respx.mock() as mock:
        route = mock.post(url__startswith=PUBLISH).respond(json={"messageId": "msg_abc"})
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            result = maintenance.enqueue()
            assert not route.called  # nothing is published before the commit
        for callback in callbacks:
            callback()
    record = TaskRecord.objects.get(pk=result.id)
    assert record.task_path == MAINTENANCE and record.status == "READY"
    assert record.qstash_message_id == "msg_abc"
    request = route.calls.last.request
    assert json.loads(request.content) == {"result_id": result.id}
    assert str(request.url) == PUBLISH + BASE + RUN
    assert request.headers["Upstash-Deduplication-Id"] == result.id
    assert result.status == TaskResultStatus.READY
    assert task_backends["default"].get_result(result.id).status == TaskResultStatus.READY


def test_arguments_stay_in_the_row(
    on_qstash: None, django_capture_on_commit_callbacks: Any
) -> None:
    from shortlist.tracker.tasks import daily_followups

    with respx.mock() as mock:
        route = mock.post(url__startswith=PUBLISH).respond(json={"messageId": "m"})
        with django_capture_on_commit_callbacks(execute=True):
            result = daily_followups.enqueue(now="2026-12-20T10:15:00+05:30")
    record = TaskRecord.objects.get(pk=result.id)
    assert record.kwargs == {"now": "2026-12-20T10:15:00+05:30"}
    assert "2026-12-20" not in route.calls.last.request.content.decode()


def test_a_failed_publish_marks_the_row_not_the_request(
    on_qstash: None, django_capture_on_commit_callbacks: Any
) -> None:
    with respx.mock() as mock:
        mock.post(url__startswith=PUBLISH).respond(500, json={"error": "down"})
        with django_capture_on_commit_callbacks(execute=True):
            result = maintenance.enqueue()  # doesn't raise
    record = TaskRecord.objects.get(pk=result.id)
    assert record.status == "FAILED" and record.error.startswith("publish: ")
    assert record.finished_at is not None


def test_a_delay_over_seven_days_is_refused(on_qstash: None) -> None:
    later = maintenance.using(run_after=timezone.now() + timedelta(days=8))
    with pytest.raises(InvalidTask, match="7 days"):
        later.enqueue()
    assert not TaskRecord.objects.exists()


def test_a_delay_within_seven_days_is_sent_to_qstash(
    on_qstash: None, django_capture_on_commit_callbacks: Any
) -> None:
    later = maintenance.using(run_after=timezone.now() + timedelta(days=2))
    with respx.mock() as mock:
        route = mock.post(url__startswith=PUBLISH).respond(json={"messageId": "m"})
        with django_capture_on_commit_callbacks(execute=True):
            later.enqueue()
    delay = int(route.calls.last.request.headers["Upstash-Delay"].removesuffix("s"))
    assert 2 * 86400 - 60 <= delay <= 2 * 86400


def test_an_unknown_result_id(on_qstash: None) -> None:
    from django.tasks.exceptions import TaskResultDoesNotExist

    with pytest.raises(TaskResultDoesNotExist):
        task_backends["default"].get_result(str(uuid4()))
    with pytest.raises(TaskResultDoesNotExist):
        task_backends["default"].get_result("not-a-uuid")


# --- /internal/tasks/run ---


def test_unsigned_requests_are_refused_and_not_run(client: Client, signed_keys: None) -> None:
    record = row()
    assert deliver(client, RUN, body_for(record), sign=False).status_code == 401
    forged = signature(BASE + RUN, body_for(record), key="sig_forged_key_not_real_000000000000")
    response = client.post(
        RUN, data=body_for(record), content_type="application/json",
        headers={"Upstash-Signature": forged},
    )  # fmt: skip
    assert response.status_code == 401
    record.refresh_from_db()
    assert record.status == "READY" and record.attempts == 0
    assert not QStashDay.objects.exists()  # only real deliveries count


def test_a_delivery_runs_the_row_once(client: Client, signed_keys: None) -> None:
    record = row()
    first = deliver(client, RUN, body_for(record))
    assert first.status_code == 200 and first.json() == {"status": "done"}
    record.refresh_from_db()
    assert record.status == "SUCCESSFUL" and record.attempts == 1
    assert record.started_at is not None and record.finished_at is not None
    # QStash delivers twice now and then: the second is acknowledged, not run.
    again = deliver(client, RUN, body_for(record))
    assert again.status_code == 200
    record.refresh_from_db()
    assert record.attempts == 1
    assert qstash.today() == 2


def test_a_row_already_running_answers_busy(client: Client, signed_keys: None) -> None:
    record = row(status="RUNNING", started_at=timezone.now(), attempts=1)
    response = deliver(client, RUN, body_for(record))
    assert response.status_code == 202
    record.refresh_from_db()
    assert record.attempts == 1


def test_a_row_cut_off_long_ago_runs_again(client: Client, signed_keys: None) -> None:
    record = row(status="RUNNING", started_at=timezone.now() - timedelta(minutes=10), attempts=1)
    assert deliver(client, RUN, body_for(record)).status_code == 200
    record.refresh_from_db()
    assert record.status == "SUCCESSFUL" and record.attempts == 2


def test_a_failing_task_asks_for_a_retry(client: Client, signed_keys: None) -> None:
    record = row("shortlist.tracker.tasks.daily_followups", kwargs={"now": "not a time"})
    response = deliver(client, RUN, body_for(record))
    assert response.status_code == 500
    record.refresh_from_db()
    assert record.status == "FAILED" and record.error == "builtins.ValueError"
    assert "not a time" not in record.error  # the class only, never the message


def test_a_path_that_isnt_ours_is_refused_for_good(client: Client, signed_keys: None) -> None:
    record = row("os.system", args=["echo hi"])
    response = deliver(client, RUN, body_for(record))
    assert response.status_code == 489
    assert response["Upstash-NonRetryable-Error"] == "true"
    record.refresh_from_db()
    assert record.status == "FAILED" and record.error.startswith("refused")


def test_a_missing_row_is_retried(client: Client, signed_keys: None) -> None:
    body = json.dumps({"result_id": str(uuid4())}).encode()
    assert deliver(client, RUN, body).status_code == 404


@pytest.mark.parametrize("body", [b"{}", b"not json", b'{"result_id": "nope"}', b"[]"])
def test_a_bad_body_is_not_retried(client: Client, signed_keys: None, body: bytes) -> None:
    response = deliver(client, RUN, body)
    assert response.status_code == 489
    assert response["Upstash-NonRetryable-Error"] == "true"


def test_only_post(client: Client, signed_keys: None) -> None:
    assert client.get(RUN).status_code == 405


# --- /internal/schedules/<name> ---


def test_a_schedule_runs_its_task_right_there(client: Client, signed_keys: None) -> None:
    path = "/internal/schedules/maintenance"
    response = deliver(client, path, b"")
    assert response.status_code == 200
    record = TaskRecord.objects.get()
    assert record.task_path == MAINTENANCE and record.status == "SUCCESSFUL"


def test_the_daily_followups_schedule(client: Client, user: User, signed_keys: None) -> None:
    services.apply(user, job_for(user), ["cold_apply"], now=timezone.now() - timedelta(days=6))
    assert deliver(client, "/internal/schedules/daily_followups", b"").status_code == 200
    assert Notification.objects.filter(user=user, kind="check").count() == 1


def test_schedules_need_a_signature_and_a_known_name(client: Client, signed_keys: None) -> None:
    assert deliver(client, "/internal/schedules/maintenance", b"", sign=False).status_code == 401
    assert deliver(client, "/internal/schedules/mine_bitcoin", b"").status_code == 404
    assert not TaskRecord.objects.exists()


# --- Counting messages ---


def test_going_over_the_budget_tells_the_admins_once_a_day(
    client: Client, signed_keys: None
) -> None:
    admin = User.objects.create_user("admin@example.com", is_staff=True)  # as after sign-in
    User.objects.create_user("someone@example.com")
    with override_settings(QSTASH_DAILY_BUDGET=2):
        for _ in range(4):
            deliver(client, RUN, body_for(row()))
    assert qstash.today() == 4
    warned = Notification.objects.filter(user=admin, kind="qstash_budget")
    assert warned.count() == 1
    assert Notification.objects.filter(kind="qstash_budget").count() == 1  # admins only
    assert "over the daily budget of 2" in warned.get().text
    assert QStashDay.objects.get().warned_at is not None


# --- The nightly clean-up ---


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.tasks@example.com")


def _age(model: Any, pk: Any, days: int, field: str = "created_at") -> None:
    model.objects.filter(pk=pk).update(**{field: timezone.now() - timedelta(days=days)})


def test_the_nightly_clean_up(user: User) -> None:
    job = job_for(user)
    other_job = job_for(user, 1)
    # Referrers only shown, 31 days ago, go with their notes; ones being worked on stay.
    shown = person(user, job, "Kavya Rao", "shown")
    asked = person(user, job, "Meera Iyer", "request_sent")
    fresh = person(user, job, "Rohan Mehta", "shown")
    note = OutreachDraft.objects.create(
        user=user, job=job, kind="connection_note", candidate_id=shown.id, body="Hi Kavya"
    )
    for p in (shown, asked):
        _age(ReferrerCandidate, p.pk, 31)
    # Emails found 31 days ago go, unless the user applied to that job; what the public
    # sources said about a company, after 30 days.
    applied_job_contact = contact(user, job, "Priya Shah", "priya.shah@northwind.example")
    unapplied = contact(user, other_job, "Dev Kumar", "dev.kumar@northwind.example")
    cold = OutreachDraft.objects.create(
        user=user, job=other_job, kind="cold_email", subject="s", body="Hi Dev",
        meta={"email_contact_id": str(unapplied.id)},
    )  # fmt: skip
    for c in (applied_job_contact, unapplied):
        _age(EmailContact, c.pk, 31)
    now = timezone.now()
    CompanyMail.objects.create(
        domain="old.example", company_key="old", checked_at=now - timedelta(days=31)
    )
    CompanyMail.objects.create(domain="new.example", company_key="new", checked_at=now)
    # What users' emails showed about a domain: a year after the last change.
    MailForm.objects.create(
        domain="old.example", form="first", went=1, updated_at=now - timedelta(days=366)
    )
    MailForm.objects.create(
        domain="new.example", form="first", went=1, updated_at=now - timedelta(days=200)
    )
    services.apply(user, job, ["email"])
    # Read notifications after 60 days; unread ones stay.
    Notification.objects.create(
        user=user, kind="check", text="t", url="/", read_at=timezone.now() - timedelta(days=61)
    )
    unread = Notification.objects.create(user=user, kind="check", text="t", url="/")
    _age(Notification, unread.pk, 90)
    # Run events after 30 days.
    run = Run.objects.create(
        user=user, job=job, billing=Run.Billing.OWNER, status=Run.Status.COMPLETED, thread_id="t"
    )
    old_event = RunEvent.objects.create(run=run, seq=1, type="progress", message="m")
    new_event = RunEvent.objects.create(run=run, seq=2, type="progress", message="m")
    _age(RunEvent, old_event.pk, 31)
    # Rate windows after 2 days; finished task rows after 30; QStash days and AI usage
    # counts after 90.
    old_window = RateCounter.objects.create(
        user=user, bucket="x", window_start=timezone.now() - timedelta(days=3), count=1
    )
    old_task = row(status="SUCCESSFUL", finished_at=timezone.now() - timedelta(days=31))
    QStashDay.objects.create(day=(timezone.now() - timedelta(days=91)).date(), messages=5)
    QStashDay.objects.create(day=timezone.now().date(), messages=5)
    for age in (91, 0):
        LlmUsageDaily.objects.create(
            pacific_date=(timezone.now() - timedelta(days=age)).date(),
            key_owner="app",
            model="gemini-3.5-flash-lite",
            requests=3,
        )

    counts = maintenance.call()

    assert set(ReferrerCandidate.objects.values_list("full_name", flat=True)) == {
        "Meera Iyer",
        "Rohan Mehta",
    }
    assert not OutreachDraft.objects.filter(pk__in=[note.pk, cold.pk]).exists()
    assert list(EmailContact.objects.values_list("pk", flat=True)) == [applied_job_contact.pk]
    assert set(Notification.objects.values_list("pk", flat=True)) == {unread.pk}
    assert list(RunEvent.objects.values_list("pk", flat=True)) == [new_event.pk]
    # The old window goes; today's (adding the jobs above made one) stays.
    assert not RateCounter.objects.filter(pk=old_window.pk).exists()
    assert RateCounter.objects.filter(bucket="job_add").exists()
    assert not TaskRecord.objects.filter(pk=old_task.pk).exists()
    assert QStashDay.objects.count() == 1
    assert list(LlmUsageDaily.objects.values_list("pacific_date", flat=True)) == [
        timezone.now().date()
    ]
    assert counts["referrer_candidates"] == 1 and counts["email_contacts"] == 1
    assert list(CompanyMail.objects.values_list("domain", flat=True)) == ["new.example"]
    assert list(MailForm.objects.values_list("domain", flat=True)) == ["new.example"]
    assert fresh.pk and asked.pk
    # Safe to run twice.
    assert maintenance.call()["referrer_candidates"] == 0


def test_maintenance_clears_expired_sessions() -> None:
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session

    old, fresh = SessionStore(), SessionStore()
    old["n"] = fresh["n"] = 1
    old.create()
    fresh.create()
    Session.objects.filter(session_key=old.session_key).update(
        expire_date=timezone.now() - timedelta(minutes=1)
    )
    assert maintenance.call()["sessions"] == 1
    assert list(Session.objects.values_list("session_key", flat=True)) == [fresh.session_key]


# --- Vercel Cron: the daily schedules without QStash ---

CRON_SECRET = "a-test-cron-secret-of-some-length"


def cron(client: Client, name: str, secret: str = CRON_SECRET) -> Any:
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    return client.get(f"/internal/cron/{name}", headers=headers)


@override_settings(CRON_SECRET=CRON_SECRET)
def test_cron_runs_a_daily_schedule(client: Client, user: User) -> None:
    services.apply(user, job_for(user), ["cold_apply"], now=timezone.now() - timedelta(days=6))
    response = cron(client, "daily_followups")
    assert response.status_code == 200 and response.json() == {"status": "done"}
    assert Notification.objects.filter(user=user, kind="check").count() == 1
    assert cron(client, "maintenance").status_code == 200
    assert TaskRecord.objects.filter(task_path=MAINTENANCE, status="SUCCESSFUL").count() == 1


@override_settings(CRON_SECRET=CRON_SECRET)
def test_cron_needs_the_secret_and_a_daily_name(client: Client) -> None:
    assert cron(client, "maintenance", secret="").status_code == 401
    assert cron(client, "maintenance", secret="not-the-secret").status_code == 401
    assert cron(client, "consume_earlybird").status_code == 404  # every 15 min: not cron
    assert cron(client, "mine_bitcoin").status_code == 404
    post = client.post("/internal/cron/maintenance", headers={"Authorization": "x"})
    assert post.status_code == 405
    assert not TaskRecord.objects.exists()


@override_settings(CRON_SECRET="")
def test_cron_without_a_secret_set_does_nothing(client: Client) -> None:
    response = cron(client, "maintenance", secret="anything")
    assert response.status_code == 503
    assert cron(client, "maintenance", secret="").status_code == 503
    assert not TaskRecord.objects.exists()
