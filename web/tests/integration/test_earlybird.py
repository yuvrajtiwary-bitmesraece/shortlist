# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird integration (spec 3.14, 9): the consumer's mapping (with a stand-in Kafka
consumer), pending alerts, dead letters, failures in a row, linking through the bot,
the Settings card, the alert button, notifications through the bot, auto-prepare and
its QStash callback, and retention. EarlyBird and QStash are mocked with respx; the
real-broker test is test_earlybird_kafka.py. Needs Postgres (CI)."""

import base64
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
import respx
from confluent_kafka import KafkaError, KafkaException
from django.db import DataError
from django.test import Client, override_settings
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.integrations.earlybird import (
    autoprepare,
    consumer,
    deliver,
    linking,
    mapping,
    signing,
)
from shortlist.integrations.earlybird.mapping import Applied
from shortlist.integrations.earlybird.models import (
    AutoPrepare,
    ConsumerState,
    DeadLetter,
    EarlyBirdLink,
    LinkCode,
    PendingAlert,
    ProcessedEvent,
)
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential
from shortlist.privacy.services import export_data
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.runs.models import Run, RunEvent
from shortlist.tasks.maintenance import maintenance
from shortlist.tracker import notify
from shortlist.tracker.models import Notification

from ..qstash_sign import BASE
from ..qstash_sign import SETTINGS as QSTASH
from ..qstash_sign import signature as qstash_signature
from .test_jobs import evidence

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "earlybird"
SECRET = "shortlist-earlybird-test-secret-not-real-0123456789"
EB = "https://earlybird.test"
NOTIFY = f"{EB}/internal/shortlist/notify"
AI = "https://shortlist-ai-test.vercel.app"
PUBLISH = "https://qstash.upstash.io/v2/publish/"
POSTING = "0193f0a1-5b11-7f42-8c0e-112233445566"
EB_USER = 4242
GEMINI_KEY = "AIzaSyTestKeyNotReal000000000000000wxyz"
ON = {
    "EARLYBIRD_ENABLED": True,
    "EARLYBIRD_BASE_URL": EB,
    "EARLYBIRD_SHARED_SECRET": SECRET,
    "EARLYBIRD_BOT_USERNAME": "earlybird_test_bot",
    "KAFKA_BOOTSTRAP_SERVERS": "kafka.test:9092",
    "KAFKA_TOPIC_PREFIX": "eb.",
    "AI_BASE_URL": AI,
    **QSTASH,
}


@pytest.fixture(autouse=True)
def enabled() -> Iterator[None]:
    deliver.reset_pause()
    with override_settings(**ON):
        yield


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.eb@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def linked(user: User, earlybird_user_id: int = EB_USER) -> EarlyBirdLink:
    return EarlyBirdLink.objects.create(
        user=user, earlybird_user_id=earlybird_user_id, linked_at=timezone.now()
    )


def event(name: str, **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))
    for key, value in changes.items():
        if key in data["payload"]:
            data["payload"][key] = value
        else:
            data[key] = value
    return data


class Message:
    def __init__(self, topic: str, value: bytes | None, offset: int, partition: int = 0):
        self._topic, self._value, self._offset, self._partition = topic, value, offset, partition

    def topic(self) -> str:
        return self._topic

    def value(self) -> bytes | None:
        return self._value

    def offset(self) -> int:
        return self._offset

    def partition(self) -> int:
        return self._partition

    def error(self) -> None:
        return None


class Metadata:
    topics = {f"eb.{suffix}": None for suffix in consumer.SUFFIXES}


class FakeConsumer:
    """Just enough of confluent_kafka.Consumer: messages come out in order, then None."""

    def __init__(self, messages: list[Message], *, unreachable: bool = False) -> None:
        self.messages = list(messages)
        self.unreachable = unreachable
        self.stored: list[int] = []
        self.commits = 0
        self.closed = False

    def list_topics(self, timeout: float) -> Metadata:
        if self.unreachable:
            raise KafkaException(KafkaError(KafkaError._TRANSPORT, "Connection refused"))
        return Metadata()

    def subscribe(self, topics: list[str], on_assign: Any = None) -> None:
        self.topics = topics

    def poll(self, timeout: float) -> Message | None:
        return self.messages.pop(0) if self.messages else None

    def store_offsets(self, message: Message) -> None:
        self.stored.append(message.offset())

    def commit(self, offsets: Any = None, asynchronous: bool = True) -> None:
        self.commits += 1

    def close(self) -> None:
        self.closed = True


def messages(*items: tuple[str, dict[str, Any] | bytes]) -> list[Message]:
    out = []
    for offset, (suffix, body) in enumerate(items):
        value = body if isinstance(body, bytes) else json.dumps(body).encode()
        out.append(Message(f"eb.{suffix}", value, offset))
    return out


def tick(fake: FakeConsumer) -> dict[str, int]:
    return consumer.tick(lambda config: fake, poll_s=0.3)


def discovered(**changes: Any) -> tuple[str, dict[str, Any]]:
    return "jobs.discovered.v1", event("posting_discovered", **changes)


def alert(**changes: Any) -> tuple[str, dict[str, Any]]:
    return "alerts.requested.v1", event("alert_requested", **changes)


def closed(**changes: Any) -> tuple[str, dict[str, Any]]:
    return "jobs.closed.v1", event("posting_closed", **changes)


# --- The consumer ---


def test_a_new_posting_becomes_one_shared_job() -> None:
    fake = FakeConsumer(messages(discovered()))
    counts = tick(fake)
    assert counts["messages"] == 1 and counts["job"] == 1
    job = Job.objects.get(eb_posting_id=POSTING)
    assert job.source == "earlybird" and job.owner is None
    assert job.title == "Software Engineer, Backend (New Grad)" and job.company == "ExampleCorp"
    assert job.location_raw == "Bengaluru, India" and "Django" in job.description
    assert fake.stored == [0] and fake.commits >= 1 and fake.closed


def test_the_same_event_twice_is_applied_once_and_new_text_is_read_again() -> None:
    tick(FakeConsumer(messages(discovered())))
    Job.objects.filter(eb_posting_id=POSTING).update(parsed={"title": "cached"})
    counts = tick(FakeConsumer(messages(discovered())))  # Kafka redelivered it
    assert counts == {"messages": 1, "duplicate": 1}
    assert Job.objects.get(eb_posting_id=POSTING).parsed == {"title": "cached"}

    changed = discovered(
        eventId="0193f0a1-7c2e-7a10-9d2b-000000000002", description="New text: now needs Go."
    )
    tick(FakeConsumer(messages(changed)))
    job = Job.objects.get(eb_posting_id=POSTING)
    assert job.description == "New text: now needs Go." and job.parsed is None
    assert Job.objects.filter(eb_posting_id=POSTING).count() == 1


def test_an_alert_for_a_linked_user_lands_in_their_inbox(user: User) -> None:
    linked(user)
    counts = tick(FakeConsumer(messages(discovered(), alert())))
    assert counts["linked"] == 1
    item = UserJob.objects.get(user=user)
    assert item.origin == "earlybird" and item.eb_score == 82
    assert item.eb_alert_id == "0193f0a1-9e3f-7c01-b2d3-e4f5a6b7c8d9"
    assert item.job.eb_posting_id == POSTING


def test_alerts_for_people_who_didnt_link_are_ignored(user: User) -> None:
    counts = tick(FakeConsumer(messages(discovered(), alert())))
    assert counts["not_linked"] == 1
    assert not UserJob.objects.exists() and not PendingAlert.objects.exists()


def test_an_alert_before_its_job_waits_for_it(user: User) -> None:
    linked(user)
    counts = tick(FakeConsumer(messages(alert())))
    assert counts["pending"] == 1 and not UserJob.objects.exists()
    assert PendingAlert.objects.get().attempts == 1  # this tick tried again already

    counts = tick(FakeConsumer(messages(discovered())))
    assert counts["pending_linked"] == 1
    assert UserJob.objects.get(user=user).eb_score == 82
    assert not PendingAlert.objects.exists()


def test_alerts_whose_job_never_comes_go_after_a_day(user: User) -> None:
    linked(user)
    tick(FakeConsumer(messages(alert())))
    PendingAlert.objects.update(received_at=timezone.now() - timedelta(hours=25))
    assert tick(FakeConsumer([]))["pending_dropped"] == 1
    assert not PendingAlert.objects.exists()


def test_a_closed_posting_is_marked() -> None:
    tick(FakeConsumer(messages(discovered(), closed())))
    job = Job.objects.get(eb_posting_id=POSTING)
    assert job.closed_at is not None and job.closed_at.day == 9


def test_poison_goes_to_dead_letters_and_the_tick_goes_on() -> None:
    poison = b'{"type": "PostingDiscovered", "version": 1, "payload": "oops"'
    fake = FakeConsumer(messages(("jobs.discovered.v1", poison), discovered()))
    counts = tick(fake)
    assert counts["dead_letter"] == 1 and counts["job"] == 1
    letter = DeadLetter.objects.get()
    assert letter.topic == "eb.jobs.discovered.v1" and letter.offset == 0
    assert letter.error == "not JSON, expected a PostingDiscovered event"
    assert base64.b64decode(letter.payload) == poison
    assert fake.stored == [0, 1]  # both done: the poison one won't come back


def test_a_message_the_database_refuses_doesnt_stop_the_rest() -> None:
    # Its offset was never committed, so every tick met it again and stopped there.
    odd = discovered(title="Backend\x00Engineer", description="Django\x00 and PostgreSQL")
    assert tick(FakeConsumer(messages(odd)))["job"] == 1
    assert Job.objects.get(eb_posting_id=POSTING).title == "Backend Engineer"

    with patch.object(mapping, "apply", side_effect=[DataError("out of range"), Applied("job")]):
        fake = FakeConsumer(messages(alert(), discovered()))
        counts = tick(fake)
    assert counts["dead_letter"] == 1 and counts["job"] == 1
    assert DeadLetter.objects.get().error == "can't be stored: DataError"
    assert fake.stored == [0, 1]


def test_kafka_unreachable_three_times_tells_the_admins_once() -> None:
    admin = User.objects.create_user("owner.eb@example.com", is_staff=True)
    for _ in range(4):
        assert tick(FakeConsumer([], unreachable=True))["unreachable"] == 1
    state = ConsumerState.objects.get()
    assert state.failures == 4 and "Connection refused" in state.last_error
    alerts = Notification.objects.filter(user=admin, kind="earlybird_down")
    assert alerts.count() == 1 and "3 times in a row" in alerts.get().text

    tick(FakeConsumer([]))
    state.refresh_from_db()
    assert state.failures == 0 and state.alerted_at is None and state.last_ok_at is not None


def test_one_tick_at_a_time() -> None:
    ConsumerState.objects.create(
        name="earlybird", lease_until=timezone.now() + timedelta(seconds=60)
    )
    assert tick(FakeConsumer(messages(discovered()))) == {"busy": 1}
    assert not Job.objects.exists()
    ConsumerState.objects.update(lease_until=timezone.now() - timedelta(seconds=1))
    assert tick(FakeConsumer(messages(discovered())))["job"] == 1
    assert ConsumerState.objects.get().lease_until is None  # given back


# --- Linking through the bot ---


def post_link(client: Client, body: dict[str, Any], *, secret: str = SECRET) -> Any:
    raw = json.dumps(body).encode()
    header = signing.sign(raw, secret, int(timezone.now().timestamp()))
    return client.post(
        "/internal/earlybird/link",
        data=raw,
        content_type="application/json",
        headers={"X-Signature": header},
    )


def test_the_bot_redeems_a_code_once(client: Client, user: User) -> None:
    code = linking.new_code(user, timezone.now()).code
    response = post_link(client, {"code": code.lower(), "earlybirdUserId": EB_USER})
    assert response.status_code == 200 and response.json() == {"status": "linked"}
    assert EarlyBirdLink.objects.get(user=user).earlybird_user_id == EB_USER
    again = post_link(client, {"code": code, "earlybirdUserId": EB_USER})
    assert again.status_code == 404 and "didn't work or expired" in again.json()["error"]


def test_expired_unknown_and_unsigned_codes_are_refused(client: Client, user: User) -> None:
    code = linking.new_code(user, timezone.now() - timedelta(minutes=11)).code
    assert post_link(client, {"code": code, "earlybirdUserId": EB_USER}).status_code == 404
    assert post_link(client, {"code": "ZZZZ2222", "earlybirdUserId": EB_USER}).status_code == 404
    fresh = linking.new_code(user, timezone.now()).code
    forged = post_link(client, {"code": fresh, "earlybirdUserId": EB_USER}, secret="guess")
    assert forged.status_code == 401
    assert post_link(client, {"code": fresh}).status_code == 400
    assert post_link(client, {"code": fresh, "earlybirdUserId": True}).status_code == 400
    assert not EarlyBirdLink.objects.exists()


def test_linking_the_same_telegram_account_again_moves_it(client: Client, user: User) -> None:
    other = User.objects.create_user("bob.eb@example.com")
    linked(other)
    code = linking.new_code(user, timezone.now()).code
    assert post_link(client, {"code": code, "earlybirdUserId": EB_USER}).status_code == 200
    assert EarlyBirdLink.objects.get(earlybird_user_id=EB_USER).user == user
    assert not EarlyBirdLink.objects.filter(user=other).exists()


def test_with_earlybird_off_the_endpoint_isnt_there(client: Client, user: User) -> None:
    code = linking.new_code(user, timezone.now()).code
    with override_settings(EARLYBIRD_ENABLED=False):
        assert post_link(client, {"code": code, "earlybirdUserId": EB_USER}).status_code == 404


# --- Settings card ---


def test_settings_offers_to_connect_only_when_enabled(signed_in: Client) -> None:
    page = signed_in.get("/settings").content.decode()
    assert "Connect EarlyBird" in page and 'id="earlybird-card"' in page
    with override_settings(EARLYBIRD_ENABLED=False):
        assert "earlybird-card" not in signed_in.get("/settings").content.decode()
        assert signed_in.get("/settings/earlybird").status_code == 404


def test_connecting_shows_a_code_and_the_telegram_link(signed_in: Client, user: User) -> None:
    page = signed_in.post("/settings/earlybird", {"action": "connect"}).content.decode()
    code = LinkCode.objects.get(user=user).code
    assert code in page and f"https://t.me/earlybird_test_bot?start=link_{code}" in page
    assert f"/link {code}" in page and "@earlybird_test_bot" in page
    signed_in.post("/settings/earlybird", {"action": "connect"})  # a new code replaces it
    assert LinkCode.objects.filter(user=user).count() == 1


def test_auto_prepare_settings_and_disconnecting(signed_in: Client, user: User) -> None:
    linked(user)
    page = signed_in.get("/settings/earlybird").content.decode()
    assert "✓ Connected" in page and "This needs your own free Gemini key" in page
    bad = signed_in.post("/settings/earlybird", {"action": "auto_prepare", "min_score": "120"})
    assert bad.status_code == 422 and "Choose a score from 0 to 100." in bad.content.decode()
    signed_in.post(
        "/settings/earlybird", {"action": "auto_prepare", "auto_prepare": "on", "min_score": "75"}
    )
    profile = get_profile(user)
    assert profile.auto_prepare and profile.auto_prepare_min_score == 75
    page = signed_in.post("/settings/earlybird", {"action": "disconnect"}).content.decode()
    assert "Connect EarlyBird" in page and not EarlyBirdLink.objects.filter(user=user).exists()


# --- The alert button ---


def test_the_alert_button_needs_sign_in(client: Client) -> None:
    response = client.get(f"/eb/{POSTING}")
    assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_the_alert_button_opens_the_job(signed_in: Client, user: User) -> None:
    tick(FakeConsumer(messages(discovered())))
    job = Job.objects.get(eb_posting_id=POSTING)
    response = signed_in.get(f"/eb/{POSTING}")
    assert response.status_code == 302 and response["Location"] == f"/jobs/{job.pk}"
    assert UserJob.objects.get(user=user, job=job).origin == "earlybird"
    signed_in.get(f"/eb/{POSTING}")  # twice is still one
    assert UserJob.objects.filter(user=user).count() == 1
    evidence(user, "Built a Django REST API used by 2,000 people")
    page = signed_in.get(f"/jobs/{job.pk}").content.decode()
    assert "From EarlyBird" in page and "Prepare (uses 1 free run)" in page
    inbox = signed_in.get("/jobs/").content.decode()
    assert "pill-eb" in inbox


def test_a_job_that_hasnt_arrived_yet_says_so(signed_in: Client) -> None:
    response = signed_in.get(f"/eb/{POSTING}")
    assert response.status_code == 404
    assert "This job is on its way" in response.content.decode()


# --- Notifications through the bot ---


def _send(user: User, capture: Any) -> Notification:
    with capture(execute=True):
        return notify.send(user.pk, "check", "Any reply from ExampleCorp?", "/applications/x")


@respx.mock
def test_notifications_go_through_the_bot_signed(
    user: User, django_capture_on_commit_callbacks: Any
) -> None:
    linked(user)
    route = respx.post(NOTIFY).respond(200, json={"status": "sent"})
    notification = _send(user, django_capture_on_commit_callbacks)
    assert route.call_count == 1
    request = route.calls[0].request
    body = json.loads(request.content)
    assert body == {
        "notificationId": str(notification.pk),
        "earlybirdUserId": EB_USER,
        "text": "Any reply from ExampleCorp?",
        "buttonText": "Open in Shortlist",
        "buttonUrl": BASE + "/applications/x",
    }
    now = int(timezone.now().timestamp())
    assert signing.verify(request.headers["X-Signature"], request.content, SECRET, now)
    notification.refresh_from_db()
    assert notification.channel == "earlybird"


@respx.mock
def test_a_404_unlinks_and_the_app_keeps_the_notification(
    user: User, django_capture_on_commit_callbacks: Any
) -> None:
    linked(user)
    respx.post(NOTIFY).respond(404)
    notification = _send(user, django_capture_on_commit_callbacks)
    assert not EarlyBirdLink.objects.filter(user=user).exists()
    notification.refresh_from_db()
    assert notification.channel == "inapp"


@respx.mock
def test_earlybird_down_retries_three_times_then_pauses(user: User) -> None:
    linked(user)
    route = respx.post(NOTIFY).mock(
        side_effect=[httpx.Response(503)] * 3 + [httpx.ConnectError("x")]
    )
    notification = Notification.objects.create(user=user, kind="check", text="Hi", url="/jobs/")
    waits: list[float] = []
    assert deliver.deliver(notification, sleep=waits.append) == "failed"
    assert route.call_count == 4 and waits == [1.0, 2.0, 4.0]
    assert deliver.deliver(notification, sleep=waits.append) == "paused"  # no new calls
    assert route.call_count == 4


def test_without_a_link_or_with_earlybird_off_nothing_is_sent(user: User) -> None:
    notification = Notification.objects.create(user=user, kind="check", text="Hi", url="/jobs/")
    assert deliver.deliver(notification) == "not_linked"
    with override_settings(EARLYBIRD_ENABLED=False):
        assert deliver.deliver(notification) == "off"


# --- Auto-prepare ---


def ready_for_auto_prepare(user: User, min_score: int = 70) -> None:
    linked(user)
    keys.save(user, "gemini", GEMINI_KEY, now=timezone.now())
    evidence(user, "Built a Django REST API used by 2,000 people")
    profile = get_profile(user)
    profile.auto_prepare, profile.auto_prepare_min_score = True, min_score
    profile.save(update_fields=["auto_prepare", "auto_prepare_min_score"])


@respx.mock
def test_a_strong_match_is_prepared_in_the_background(user: User) -> None:
    ready_for_auto_prepare(user)
    route = respx.post(url__startswith=PUBLISH).respond(200, json={"messageId": "msg_1"})
    counts = tick(FakeConsumer(messages(discovered(), alert())))
    assert counts["auto_started"] == 1
    run = Run.objects.get(user=user)
    assert (run.status, run.billing, run.thread_id) == ("queued", "own_key", str(run.pk))
    assert AutoPrepare.objects.filter(run=run, notified_at__isnull=True).exists()
    assert UserJob.objects.get(user=user).status == "preparing"
    request = route.calls[0].request
    assert str(request.url).endswith(f"shortlist-ai-test.vercel.app/internal/runs/{run.pk}/execute")
    assert request.headers["Upstash-Callback"] == f"{BASE}/internal/earlybird/prepared/{run.pk}"
    assert request.headers["Upstash-Failure-Callback"] == request.headers["Upstash-Callback"]
    assert request.headers["Upstash-Retries"] == "1"
    assert json.loads(request.content) == {"run_id": str(run.pk)}


@pytest.mark.parametrize(
    ("setup", "outcome"),
    [
        ("below_score", "auto_below_score"),
        ("no_key", "auto_no_key"),
        ("off", "auto_off"),
    ],
)
def test_who_isnt_auto_prepared(user: User, setup: str, outcome: str) -> None:
    ready_for_auto_prepare(user, min_score=90 if setup == "below_score" else 70)
    if setup == "no_key":
        ApiCredential.objects.filter(user=user).delete()
    if setup == "off":
        Profile.objects.filter(user=user).update(auto_prepare=False)
    counts = tick(FakeConsumer(messages(discovered(), alert())))
    assert counts[outcome] == 1 and not Run.objects.exists()
    assert UserJob.objects.get(user=user).status == "new"  # in the inbox all the same


@respx.mock
def test_at_most_three_a_day(user: User) -> None:
    ready_for_auto_prepare(user)
    respx.post(url__startswith=PUBLISH).respond(200, json={"messageId": "msg_1"})
    for n in range(4):
        job = Job.objects.create(
            source="earlybird",
            eb_posting_id=f"posting-{n}",
            description="x",
            description_sha256="x",
        )
        item = UserJob.objects.create(user=user, job=job, origin="earlybird", eb_score=90)
        outcome = autoprepare.consider(item, 90, timezone.now())
        if n < 3:
            assert outcome == "started"
            Run.objects.filter(job=job).update(status="awaiting_input")  # done, not blocking
        else:
            assert outcome == "daily_limit"


@respx.mock
def test_if_qstash_refuses_the_run_fails_and_the_job_stays_new(user: User) -> None:
    ready_for_auto_prepare(user)
    respx.post(url__startswith=PUBLISH).respond(500)
    counts = tick(FakeConsumer(messages(discovered(), alert())))
    assert counts["auto_publish_failed"] == 1
    run = Run.objects.get(user=user)
    assert run.status == "failed" and run.error_message == autoprepare.STUCK
    assert UserJob.objects.get(user=user).status == "new"


# --- The callback ---


def background_run(user: User, status: str, kind: str = "review") -> Run:
    tick(FakeConsumer(messages(discovered())))
    job = Job.objects.get(eb_posting_id=POSTING)
    UserJob.objects.create(user=user, job=job, origin="earlybird", status="preparing")
    run = Run.objects.create(
        user=user, job=job, billing="own_key", status=status, thread_id="t", error_message=""
    )
    AutoPrepare.objects.create(run=run, user=user)
    if status == "awaiting_input":
        RunEvent.objects.create(
            run=run, seq=1, type="awaiting_input", step="human_review", data={"kind": kind}
        )
    return run


def callback(client: Client, run_id: UUID, *, sign: bool = True) -> Any:
    path = f"/internal/earlybird/prepared/{run_id}"
    body = json.dumps({"status": 200, "body": base64.b64encode(b"{}").decode()}).encode()
    headers = {"Upstash-Signature": qstash_signature(BASE + path, body)} if sign else {}
    return client.post(path, data=body, content_type="application/json", headers=headers)


def test_ready_to_review_reaches_the_user_once(client: Client, user: User) -> None:
    run = background_run(user, "awaiting_input")
    assert callback(client, run.pk, sign=False).status_code == 401
    response = callback(client, run.pk)
    assert response.status_code == 200 and response.json() == {"status": "notified"}
    note = Notification.objects.get(user=user, kind="prepared")
    assert note.text.startswith("Ready to review: Software Engineer, Backend (New Grad) at ")
    assert note.url == f"/jobs/{run.job_id}"
    assert callback(client, run.pk).json() == {"status": "already"}
    assert Notification.objects.filter(user=user, kind="prepared").count() == 1


def test_a_deal_breaker_question_and_a_failure_say_so(client: Client, user: User) -> None:
    run = background_run(user, "awaiting_input", kind="knockout_confirm")
    callback(client, run.pk)
    assert "one question for you" in Notification.objects.get(kind="prepared").text
    Notification.objects.all().delete()
    AutoPrepare.objects.all().delete()
    Run.objects.filter(pk=run.pk).update(status="failed", error_message="Google said no.")
    AutoPrepare.objects.create(run=run, user=user)
    callback(client, run.pk)
    text = Notification.objects.get(kind="prepared").text
    assert text.startswith("Shortlist couldn't prepare") and text.endswith("Google said no.")
    assert UserJob.objects.get(user=user).status == "new"


def test_a_callback_while_it_still_runs_waits_for_the_sweep(client: Client, user: User) -> None:
    run = background_run(user, "running")
    assert callback(client, run.pk).json() == {"status": "running"}
    Run.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(minutes=21))
    counts = autoprepare.sweep(timezone.now())
    assert counts == {"auto_stuck": 1, "auto_notified": 1}
    run.refresh_from_db()
    assert run.status == "failed" and run.error_message == autoprepare.STUCK
    assert Notification.objects.filter(user=user, kind="prepared").exists()


# --- Retention and privacy ---


def test_maintenance_cleans_up_earlybird_rows(user: User) -> None:
    old = timezone.now() - timedelta(days=15)
    lonely = Job.objects.create(
        source="earlybird", eb_posting_id="lonely", description="x", description_sha256="x"
    )
    kept = Job.objects.create(
        source="earlybird", eb_posting_id="kept", description="x", description_sha256="y"
    )
    Job.objects.filter(pk__in=[lonely.pk, kept.pk]).update(created_at=old)
    UserJob.objects.create(user=user, job=kept, origin="earlybird")
    ProcessedEvent.objects.create(event_id="e1", consumer="shortlist", processed_at=old)
    DeadLetter.objects.create(topic="t", partition=0, offset=1, error="x", payload="")
    DeadLetter.objects.update(created_at=timezone.now() - timedelta(days=31))
    LinkCode.objects.create(
        code="OLDCODE2", user=user, expires_at=timezone.now() - timedelta(days=2)
    )
    result = maintenance.call()
    assert result["earlybird_jobs"] == 1 and result["processed_events"] == 1
    assert result["dead_letters"] == 1 and result["link_codes"] == 1
    assert list(Job.objects.values_list("eb_posting_id", flat=True)) == ["kept"]


def test_the_export_includes_the_link(user: User) -> None:
    link = linked(user)
    data = export_data(user, timezone.now())
    assert data["earlybird"] == {"earlybird_user_id": EB_USER, "linked_at": link.linked_at}
