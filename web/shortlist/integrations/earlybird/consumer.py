# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The EarlyBird consumer (spec 3.14): a task QStash starts every 15 minutes.

Each tick reads EarlyBird's three topics as the consumer group `shortlist` for up to
25 s or 500 messages, applies each event in its own database transaction, and commits
the Kafka offsets of what it applied afterwards. A crash in between replays a few
events, which processed_events makes harmless.

`auto.offset.reset=latest`: no backfill when the group first starts. A partition with
no committed offset yet starts at its end, and that position is committed at the end
of the same tick, even if nothing arrived. Otherwise every tick would start at the end
again and lose what arrived between ticks.

Kafka unreachable: the tick logs it and stops; after 3 failures in a row the admins
get one notification. Poison messages go to dead_letters and the tick goes on.
"""

import base64
import logging
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import DataError, transaction
from django.db.models import Q
from django.tasks import task
from django.utils import timezone

from shortlist.tracker import notify

from . import autoprepare, events, mapping
from .mapping import Applied
from .models import ConsumerState, DeadLetter

logger = logging.getLogger(__name__)

POLL_S = 25.0
MAX_MESSAGES = 500
CONNECT_TIMEOUT_S = 10.0
LEASE = timedelta(seconds=120)
ALERT_AFTER = 3
DEAD_LETTER_BYTES = 32 * 1024
SUFFIXES = (events.DISCOVERED, events.ALERTS, events.CLOSED)


class KafkaUnreachable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason[:300]


def pem(value: str) -> str:
    """PEM text the way EarlyBird reads it (its KafkaClients.pem): surrounding quotes and
    Windows newlines are fine, and a value on one line with literal \\n is unfolded."""
    text = value.strip()
    if len(text) > 1 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1].strip()
    text = text.replace("\r\n", "\n")
    if "\n" not in text:
        text = text.replace("\\n", "\n")
    return text.strip() + "\n"


def topics() -> list[str]:
    return [settings.KAFKA_TOPIC_PREFIX + suffix for suffix in SUFFIXES]


def kafka_config() -> dict[str, Any]:
    """librdkafka settings from the KAFKA_* variables (the same names as EarlyBird's)."""
    protocol = settings.KAFKA_SECURITY_PROTOCOL.strip().upper()
    config: dict[str, Any] = {
        "bootstrap.servers": settings.KAFKA_BOOTSTRAP_SERVERS.strip(),
        "client.id": "shortlist-consumer",
        "group.id": settings.KAFKA_GROUP_ID,
        "security.protocol": protocol,
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,  # stored only once its transaction committed
        "auto.offset.reset": "latest",
        "allow.auto.create.topics": False,
        "reconnect.backoff.max.ms": 10_000,
        "socket.connection.setup.timeout.ms": 10_000,
    }
    if protocol in ("SSL", "SASL_SSL"):
        config["ssl.ca.pem"] = pem(settings.KAFKA_SSL_CA_PEM)
    if protocol == "SSL":
        config["ssl.certificate.pem"] = pem(settings.KAFKA_SSL_CERT_PEM)
        config["ssl.key.pem"] = pem(settings.KAFKA_SSL_KEY_PEM)
    elif protocol == "SASL_SSL":
        config["sasl.mechanism"] = settings.KAFKA_SASL_MECHANISM.strip()
        config["sasl.username"] = settings.KAFKA_SASL_USERNAME
        config["sasl.password"] = settings.KAFKA_SASL_PASSWORD
    elif protocol != "PLAINTEXT":
        raise ValueError(
            f"KAFKA_SECURITY_PROTOCOL must be SSL, SASL_SSL or PLAINTEXT, not {protocol}"
        )
    return config


def _real_consumer(config: dict[str, Any]) -> Any:
    from confluent_kafka import Consumer

    return Consumer(config, logger=logger)


# --- One tick at a time, and failures in a row ---


def _lease(now: datetime) -> bool:
    ConsumerState.objects.get_or_create(name=ConsumerState.NAME)
    free = Q(lease_until__isnull=True) | Q(lease_until__lt=now)
    taken = ConsumerState.objects.filter(free, name=ConsumerState.NAME).update(
        lease_until=now + LEASE
    )
    return taken == 1


def _release() -> None:
    ConsumerState.objects.filter(name=ConsumerState.NAME).update(lease_until=None)


def _succeeded(now: datetime, lag: int | None = None) -> None:
    ConsumerState.objects.filter(name=ConsumerState.NAME).update(
        failures=0, last_ok_at=now, lag=lag, last_error="", alerted_at=None
    )


def _failed(reason: str, now: datetime) -> None:
    logger.error("earlybird kafka unreachable reason=%s", reason)
    with transaction.atomic():
        state = ConsumerState.objects.select_for_update().get(name=ConsumerState.NAME)
        state.failures += 1
        state.last_error = reason[:300]
        alert = state.failures >= ALERT_AFTER and state.alerted_at is None
        if alert:
            state.alerted_at = now
        state.save(update_fields=["failures", "last_error", "alerted_at", "updated_at"])
    if alert:
        notify.admins(
            "earlybird_down",
            f"EarlyBird's Kafka didn't answer {state.failures} times in a row: EarlyBird jobs "
            "and alerts are waiting. Check KAFKA_* and Aiven's console.",
            "/admin/",
        )


# --- Reading ---


def _dead_letter(message: Any, reason: str) -> Applied:
    raw = message.value() or b""
    DeadLetter.objects.create(
        topic=message.topic()[:200],
        partition=message.partition(),
        offset=message.offset(),
        error=reason,
        payload=base64.b64encode(raw[:DEAD_LETTER_BYTES]).decode(),
    )
    logger.error(
        "earlybird dead letter topic=%s partition=%s offset=%s reason=%s",
        message.topic(),
        message.partition(),
        message.offset(),
        reason,
    )
    return Applied("dead_letter")


def _handle(message: Any) -> Applied:
    suffix = events.topic_suffix(message.topic(), settings.KAFKA_TOPIC_PREFIX)
    try:
        envelope = events.parse(suffix, message.value())
    except events.Poison as exc:
        return _dead_letter(message, exc.reason)
    try:
        return mapping.apply(envelope, timezone.now())
    except (DataError, ValueError) as exc:  # the database can't hold it: it never will
        return _dead_letter(message, f"can't be stored: {type(exc).__name__}")


def _read(
    factory: Callable[[dict[str, Any]], Any],
    counts: Counter[str],
    arrived: list[Applied],
    poll_s: float,
    max_messages: int,
) -> int | None:
    """Reads and applies what arrived; returns the lag left after the commit."""
    from confluent_kafka import KafkaError, KafkaException, TopicPartition

    try:
        consumer = factory(kafka_config())
    except KafkaException as exc:
        raise KafkaUnreachable(str(exc)) from None
    starts: dict[tuple[str, int], int] = {}  # partitions new to the group: their end
    stored: set[tuple[str, int]] = set()

    def on_assign(client: Any, partitions: list[Any]) -> None:
        """Partitions the group has never committed start at their end (no backfill),
        and that start is committed at the end of this tick (`_commit`)."""
        positions = client.committed(partitions, timeout=CONNECT_TIMEOUT_S)
        for tp in positions:
            if tp.offset < 0:
                _, high = client.get_watermark_offsets(tp, timeout=CONNECT_TIMEOUT_S, cached=False)
                tp.offset = high
                starts[(tp.topic, tp.partition)] = high
        client.assign(positions)

    read_all = False
    try:
        try:
            metadata = consumer.list_topics(timeout=CONNECT_TIMEOUT_S)
        except KafkaException as exc:
            raise KafkaUnreachable(str(exc.args[0]) if exc.args else "no answer") from None
        missing = [name for name in topics() if name not in metadata.topics]
        if missing:
            logger.warning("earlybird topics missing=%s", ",".join(missing))
        consumer.subscribe(topics(), on_assign=on_assign)
        deadline = time.monotonic() + poll_s
        while counts["messages"] < max_messages:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            message = consumer.poll(min(1.0, left))
            if message is None:
                continue
            error = message.error()
            if error is not None:
                if error.code() != KafkaError._PARTITION_EOF:
                    counts["kafka_errors"] += 1
                    logger.warning("earlybird kafka error=%s", error.str()[:200])
                continue
            counts["messages"] += 1
            applied = _handle(message)
            counts[applied.outcome] += 1
            if applied.user_job is not None:
                arrived.append(applied)
            consumer.store_offsets(message=message)
            stored.add((message.topic(), message.partition()))
        read_all = True
    finally:
        _commit(consumer, starts, stored, KafkaException, TopicPartition)
        lag = _lag(consumer) if read_all else None
        consumer.close()
    return lag


def _lag(consumer: Any) -> int | None:
    """Messages still waiting after this tick: each assigned partition's end minus the
    group's committed offset, added up. Best effort, for /status: None if the broker
    doesn't say."""
    try:
        assigned = consumer.assignment()
        if not assigned:
            return None
        total = 0
        for tp in consumer.committed(assigned, timeout=CONNECT_TIMEOUT_S):
            _, high = consumer.get_watermark_offsets(tp, timeout=CONNECT_TIMEOUT_S, cached=False)
            if tp.offset >= 0 and high >= 0:
                total += max(0, high - tp.offset)
        return total
    except Exception as exc:
        logger.warning("earlybird lag unknown error=%s", type(exc).__name__)
        return None


def _commit(
    consumer: Any,
    starts: dict[tuple[str, int], int],
    stored: set[tuple[str, int]],
    kafka_exception: type[Exception],
    topic_partition: Any,
) -> None:
    fresh = [
        topic_partition(topic, partition, offset)
        for (topic, partition), offset in starts.items()
        if (topic, partition) not in stored and offset >= 0
    ]
    try:
        if fresh:
            consumer.commit(offsets=fresh, asynchronous=False)
        if stored:
            consumer.commit(asynchronous=False)
    except kafka_exception as exc:
        logger.warning("earlybird commit failed error=%s", str(exc)[:200])


# --- The task ---


def tick(
    factory: Callable[[dict[str, Any]], Any] | None = None,
    *,
    poll_s: float = POLL_S,
    max_messages: int = MAX_MESSAGES,
) -> dict[str, int]:
    if not (settings.EARLYBIRD_ENABLED and settings.KAFKA_BOOTSTRAP_SERVERS):
        return {"skipped": 1}
    if not _lease(timezone.now()):
        return {"busy": 1}
    counts: Counter[str] = Counter()
    arrived: list[Applied] = []
    try:
        try:
            lag = _read(factory or _real_consumer, counts, arrived, poll_s, max_messages)
        except KafkaUnreachable as exc:
            counts["unreachable"] += 1
            _failed(exc.reason, timezone.now())
        else:
            _succeeded(timezone.now(), lag)
        pending, more = mapping.retry_pending(timezone.now())
        counts.update(pending)
        arrived.extend(more)
        for applied in arrived:
            if applied.user_job is not None:
                outcome = autoprepare.consider(applied.user_job, applied.score, timezone.now())
                counts[f"auto_{outcome}"] += 1
        counts.update(autoprepare.sweep(timezone.now()))
    finally:
        _release()
    return {key: value for key, value in counts.items() if value}


@task
def consume_earlybird() -> dict[str, int]:
    return tick()
