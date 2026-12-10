# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The EarlyBird consumer against a real Kafka broker (spec 9): CI starts one (the
apache/kafka image, PLAINTEXT); without KAFKA_TEST_BOOTSTRAP these are skipped. Each
test gets its own topics and consumer group."""

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient, NewTopic
from django.test import override_settings
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.integrations.earlybird import consumer
from shortlist.integrations.earlybird.models import ConsumerState, DeadLetter, EarlyBirdLink
from shortlist.jobs.models import Job, UserJob

BOOTSTRAP = os.environ.get("KAFKA_TEST_BOOTSTRAP", "")
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "earlybird"

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(not BOOTSTRAP, reason="needs a Kafka broker (KAFKA_TEST_BOOTSTRAP, CI)"),
]


@pytest.fixture
def prefix() -> Iterator[str]:
    name = f"t{uuid.uuid4().hex[:10]}."
    admin = AdminClient({"bootstrap.servers": BOOTSTRAP})
    topics = [name + suffix for suffix in consumer.SUFFIXES]
    created = admin.create_topics(
        [NewTopic(topic, num_partitions=2, replication_factor=1) for topic in topics]
    )
    for future in created.values():
        future.result(timeout=30)
    settings = {
        "EARLYBIRD_ENABLED": True,
        "KAFKA_BOOTSTRAP_SERVERS": BOOTSTRAP,
        "KAFKA_SECURITY_PROTOCOL": "PLAINTEXT",
        "KAFKA_TOPIC_PREFIX": name,
        "KAFKA_GROUP_ID": f"shortlist-{name}",
    }
    with override_settings(**settings):
        yield name
    admin.delete_topics(topics)


def produce(prefix: str, items: list[tuple[str, bytes]]) -> None:
    producer = Producer({"bootstrap.servers": BOOTSTRAP})
    for suffix, value in items:
        producer.produce(prefix + suffix, value=value)
    assert producer.flush(30) == 0


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def test_events_from_a_real_broker_are_applied_once(prefix: str) -> None:
    user = User.objects.create_user("asha.kafka@example.com")
    EarlyBirdLink.objects.create(user=user, earlybird_user_id=4242, linked_at=timezone.now())

    # Before anything is sent: the group starts at the end and remembers it.
    first = consumer.tick(poll_s=10)
    assert "unreachable" not in first and "messages" not in first

    produce(
        prefix,
        [
            ("jobs.discovered.v1", fixture("posting_discovered")),
            ("alerts.requested.v1", fixture("alert_requested")),
            ("jobs.discovered.v1", b"not json at all"),
        ],
    )
    counts = consumer.tick(poll_s=20, max_messages=3)
    assert counts["messages"] == 3 and counts["job"] == 1 and counts["dead_letter"] == 1
    # Topics aren't ordered with each other: the alert may wait for its job a moment.
    assert counts.get("linked", 0) + counts.get("pending_linked", 0) == 1
    job = Job.objects.get(
        eb_posting_id=json.loads(fixture("posting_discovered"))["payload"]["postingId"]
    )
    assert UserJob.objects.get(user=user, job=job).eb_score == 82
    assert DeadLetter.objects.get().topic == prefix + "jobs.discovered.v1"

    # The offsets were committed: nothing comes back.
    again = consumer.tick(poll_s=8)
    assert "messages" not in again
    assert ConsumerState.objects.get().lag == 0  # /status: nothing left waiting


def test_an_unreachable_broker_is_reported_not_raised(prefix: str) -> None:
    with override_settings(KAFKA_BOOTSTRAP_SERVERS="127.0.0.1:1"):
        assert consumer.tick(poll_s=1) == {"unreachable": 1}
