# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Reminders (tracker/reminders.py, reminder_views.py): turning notifications on and off
for a browser, the tests of each channel, email on and off, the one-click stop link, the
service worker, and the daily pass (who gets reminded, when, and which subscriptions are
dropped). Push services are mocked with respx; emails stay in django.core.mail.outbox.
Needs Postgres (CI)."""

import json
import smtplib
from datetime import timedelta
from typing import Any

import pytest
import respx
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.test import Client, override_settings
from django.utils import timezone

from shortlist.accounts.demo import DEMO_EMAIL
from shortlist.accounts.models import User
from shortlist.tracker import reminders
from shortlist.tracker.models import PushSubscription, Reminders

from ..unit.test_reminders import AS_PRIVATE, AUTH, UA_PUBLIC
from .test_todo import approved
from .test_tracker import job_for

pytestmark = pytest.mark.django_db

FCM = "https://fcm.googleapis.com/fcm/send/"
EMAIL = {
    "REMINDER_EMAIL_ADDRESS": "shortlist.app@gmail.com",
    "REMINDER_EMAIL_APP_PASSWORD": "test-app-password-not-real",
}
PUSH = {"VAPID_PRIVATE_KEY": AS_PRIVATE}


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.remind@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def subscription(endpoint: str = FCM + "a1", **extra: Any) -> dict[str, Any]:
    return {"endpoint": endpoint, "keys": {"p256dh": UA_PUBLIC, "auth": AUTH}, **extra}


def subscribe(client: Client, body: dict[str, Any]) -> Any:
    return client.post("/reminders/push", data=json.dumps(body), content_type="application/json")


def device(user: User, name: str = "a1") -> PushSubscription:
    return PushSubscription.objects.create(
        user=user, endpoint=FCM + name, p256dh=UA_PUBLIC, auth=AUTH, device="Chrome on Android"
    )


# --- Turning notifications on and off ---


@override_settings(**PUSH)
def test_settings_shows_the_card(signed_in: Client) -> None:
    page = signed_in.get("/settings").content.decode()
    assert 'id="reminders-card"' in page and "js/push.js" in page


def test_looking_at_settings_saves_nothing(signed_in: Client, user: User) -> None:
    signed_in.get("/settings")
    assert not Reminders.objects.filter(user=user).exists()  # email is on until you say


def test_a_browser_subscribes_and_unsubscribes(signed_in: Client, user: User) -> None:
    response = subscribe(signed_in, subscription(device="Chrome on Android"))
    assert response.status_code == 200 and response.json() == {"devices": 1}
    saved = PushSubscription.objects.get(user=user)
    assert saved.device == "Chrome on Android" and saved.p256dh == UA_PUBLIC
    assert subscribe(signed_in, subscription()).json() == {"devices": 1}  # the same one again
    removed = signed_in.post(
        "/reminders/push/remove",
        data=json.dumps({"endpoint": FCM + "a1"}),
        content_type="application/json",
    )
    assert removed.json() == {"devices": 0}


@pytest.mark.parametrize(
    "body",
    [
        subscription("https://evil.example/push"),
        subscription("http://fcm.googleapis.com/fcm/send/x"),
        {"endpoint": FCM + "x", "keys": {"p256dh": "short", "auth": AUTH}},
        {"endpoint": FCM + "x", "keys": {"p256dh": UA_PUBLIC, "auth": "AAAA"}},
        {"endpoint": FCM + "x"},
        [],
    ],
)
def test_odd_subscriptions_are_refused(signed_in: Client, body: Any) -> None:
    assert subscribe(signed_in, body).status_code == 400
    assert not PushSubscription.objects.exists()


def test_the_same_browser_moves_to_whoever_signs_in(client: Client, user: User) -> None:
    device(user)
    other = User.objects.create_user("bob.remind@example.com")
    client.force_login(other)
    subscribe(client, subscription())
    assert PushSubscription.objects.get().user == other


def test_at_most_ten_devices(signed_in: Client, user: User) -> None:
    for n in range(12):
        subscribe(signed_in, subscription(FCM + f"d{n}"))
    assert PushSubscription.objects.filter(user=user).count() == reminders.MAX_DEVICES


def test_signed_out_and_csrf(client: Client) -> None:
    assert subscribe(client, subscription()).status_code == 302
    checked = Client(enforce_csrf_checks=True)
    checked.force_login(User.objects.create_user("c@example.com"))
    assert subscribe(checked, subscription()).status_code == 403


# --- Tests of each channel ---


def test_a_test_notification_needs_the_key(signed_in: Client, user: User) -> None:
    device(user)
    assert signed_in.post("/reminders/push/test").status_code == 503


@override_settings(**PUSH)
def test_a_test_notification(signed_in: Client, user: User) -> None:
    device(user)
    with respx.mock() as mock:
        route = mock.post(FCM + "a1").respond(201)
        response = signed_in.post("/reminders/push/test")
    assert response.json() == {"sent": 1} and route.called


@override_settings(**PUSH)
def test_a_dead_subscription_is_dropped_and_said(signed_in: Client, user: User) -> None:
    device(user)
    with respx.mock() as mock:
        mock.post(FCM + "a1").respond(410)
        response = signed_in.post("/reminders/push/test")
    assert response.status_code == 502 and not PushSubscription.objects.exists()


@override_settings(**PUSH)
def test_five_tests_a_day(signed_in: Client, user: User) -> None:
    device(user)
    with respx.mock() as mock:
        mock.post(FCM + "a1").respond(201)
        codes = [signed_in.post("/reminders/push/test").status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]


def test_email_on_off_and_a_test(signed_in: Client, user: User) -> None:
    missing = signed_in.post("/reminders/email", {"action": "test"}).content.decode()
    assert "Not set up on this site yet" in missing and not mail.outbox
    with override_settings(**EMAIL):
        row = signed_in.post("/reminders/email", {"action": "test"}).content.decode()
        assert "Sent to asha.remind@example.com" in row
        assert mail.outbox[0].subject == "Test: Nothing is waiting on you"
        off = signed_in.post("/reminders/email", {"action": "off"}).content.decode()
        assert "Off" in off and 'value="on"' in off
    assert Reminders.objects.get(user=user).email is False


# --- Stopping the emails from the link ---


def test_the_stop_link(client: Client, user: User) -> None:
    link = reminders.stop_url(user).split("/reminders/stop/")[1]
    page = client.get(f"/reminders/stop/{link}").content.decode()
    assert "Stop reminder emails?" in page and "asha.remind@example.com" in page
    assert Reminders.objects.filter(user=user, email=False).count() == 0
    # Mail apps' one-click stop posts with no CSRF token and no session.
    one_click = Client(enforce_csrf_checks=True).post(
        f"/reminders/stop/{link}", {"List-Unsubscribe": "One-Click"}
    )
    assert one_click.status_code == 200 and "Stopped" in one_click.content.decode()
    assert Reminders.objects.get(user=user).email is False


def test_a_broken_stop_link(client: Client, user: User) -> None:
    link = reminders.stop_url(user).split("/reminders/stop/")[1]
    assert client.get(f"/reminders/stop/{link[:-3]}xyz").status_code == 404


def test_the_service_worker(client: Client) -> None:
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
    assert response["Cache-Control"] == "no-cache"


# --- The daily pass ---


def deadline() -> float:
    return float("inf")


@override_settings(**PUSH, **EMAIL)
def test_the_daily_pass(user: User) -> None:
    now = timezone.now()
    approved(user, job_for(user, 1, "Globex"), now - timedelta(hours=3))
    device(user)
    quiet = User.objects.create_user("quiet@example.com")  # nothing waiting
    job_for(quiet, 2, "Initech")

    with respx.mock() as mock:
        route = mock.post(FCM + "a1").respond(201)
        result = reminders.run_daily(now, deadline())
        assert route.call_count == 1
        # The next day nothing new is waiting: no reminder.
        again = reminders.run_daily(now + timedelta(days=1), deadline())
        # Three days on, the same thing still waits: one more.
        later = reminders.run_daily(now + timedelta(days=3), deadline())
    assert (result.reminded, result.pushed, result.emailed) == (1, 1, 1)
    assert again.reminded == 0 and later.reminded == 1
    first = mail.outbox[0]
    assert first.to == ["asha.remind@example.com"] and first.subject == "1 thing is waiting on you"
    assert "Apply to Globex" in first.body
    state = Reminders.objects.get(user=user)
    assert state.last_keys and state.last_keys[0].startswith("apply:")
    assert not Reminders.objects.filter(user=quiet, last_sent_at__isnull=False).exists()


@override_settings(**PUSH, **EMAIL)
def test_email_off_and_a_gone_browser(user: User) -> None:
    now = timezone.now()
    approved(user, job_for(user, 1, "Globex"), now)
    device(user)
    Reminders.objects.create(user=user, email=False)
    with respx.mock() as mock:
        mock.post(FCM + "a1").respond(410)
        result = reminders.run_daily(now, deadline())
    assert (result.reminded, result.emailed) == (0, 0) and not mail.outbox
    assert not PushSubscription.objects.exists()
    assert Reminders.objects.get(user=user).last_sent_at is None  # nothing reached them


@override_settings(**EMAIL)
def test_the_demo_account_is_never_reminded() -> None:
    demo = User.objects.create_user(DEMO_EMAIL)
    approved(demo, job_for(demo, 1, "Globex"), timezone.now())
    assert reminders.run_daily(timezone.now(), deadline()).reminded == 0
    assert not mail.outbox


@override_settings(**EMAIL, CRON_SECRET="a-test-cron-secret-of-some-length")
def test_the_cron_runs_the_reminders(client: Client, user: User) -> None:
    approved(user, job_for(user, 1, "Globex"), timezone.now())
    response = client.get(
        "/internal/cron/daily_reminders",
        headers={"Authorization": "Bearer a-test-cron-secret-of-some-length"},
    )
    assert response.status_code == 200
    assert len(mail.outbox) == 1


def test_the_export_lists_devices_not_their_keys(signed_in: Client, user: User) -> None:
    device(user)
    Reminders.objects.create(user=user, email=False)
    data = json.loads(signed_in.post("/privacy/export").content)
    assert data["reminders"]["devices"][0]["device"] == "Chrome on Android"
    assert data["reminders"]["settings"][0]["email"] is False
    assert UA_PUBLIC not in json.dumps(data)


class FlakyGmail(BaseEmailBackend):
    """Counts sign-ins, and drops the connection on the first email (delta 2026-12-09)."""

    signins = 0
    sent: list[str] = []

    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        self.connected = False

    def open(self) -> bool:
        if self.connected:
            return False
        FlakyGmail.signins += 1
        self.connected = True
        return True

    def close(self) -> None:
        self.connected = False

    def send_messages(self, email_messages: Any) -> int:
        self.open()
        if FlakyGmail.signins == 1 and not FlakyGmail.sent:
            FlakyGmail.sent.append("dropped")
            raise smtplib.SMTPServerDisconnected("gone")
        FlakyGmail.sent += [m.to[0] for m in email_messages]
        return len(email_messages)


@override_settings(**{**EMAIL, "REMINDER_EMAIL_BACKEND": f"{__name__}.FlakyGmail"})
def test_one_sign_in_a_pass_and_a_dropped_connection_is_opened_again(user: User) -> None:
    now = timezone.now()
    others = [User.objects.create_user(f"also{n}@example.com") for n in range(3)]
    for n, who in enumerate([user, *others], start=1):
        approved(who, job_for(who, n, "Globex"), now)
    FlakyGmail.signins, FlakyGmail.sent = 0, []

    result = reminders.run_daily(now, deadline())

    # The first email met a dropped connection; the next signed in again and the rest
    # went on that one connection.
    assert (result.emailed, result.failed) == (3, 1)
    assert FlakyGmail.signins == 2 and len(FlakyGmail.sent) == 4


@override_settings(**EMAIL)
def test_someone_with_nowhere_to_send_isnt_looked_at(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    approved(user, job_for(user, 1, "Globex"), timezone.now())
    Reminders.objects.create(user=user, email=False)  # no email, and no browser

    def looked(*args: Any) -> None:
        pytest.fail("worked out what's waiting for someone with nowhere to send it")

    monkeypatch.setattr(reminders.todo, "waiting", looked)
    assert reminders.run_daily(timezone.now(), deadline()).reminded == 0


@override_settings(**EMAIL)
def test_a_pass_running_alongside_sends_nothing_twice(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    approved(user, job_for(user, 1, "Globex"), now)
    real = reminders.todo.waiting

    def another_pass_got_there_first(who: User, when: Any) -> Any:
        items = real(who, when)
        Reminders.objects.filter(user=who).update(last_sent_at=when)  # it sent one
        return items

    monkeypatch.setattr(reminders.todo, "waiting", another_pass_got_there_first)
    assert reminders.run_daily(now, deadline()).reminded == 0
    assert not mail.outbox
