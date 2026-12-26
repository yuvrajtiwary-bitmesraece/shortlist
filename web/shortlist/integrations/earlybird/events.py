# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird's Kafka events, read the way EarlyBird writes them (spec 3.14).

Checked against EarlyBird's code (events/EventEnvelope.java, EventJson.java and the
payload records, commit ef02fac): UTF-8 JSON `{eventId, type, version, occurredAt,
producer, traceId, payload}`; `type` is the payload's class name and a v1 topic only
carries version 1; times are ISO-8601 instants; unknown fields are ignored, so EarlyBird
can add one first. Two fields the spec doesn't list are read too: `baseline` on
PostingDiscovered and `recent` on AlertRequested. AlertRequested's `userId` is a number
(EarlyBird's user id, a long), and descriptions are up to 6,000 UTF-8 bytes.

Anything that doesn't fit is a poison message (`Poison`): retrying can't fix it, so it
goes to dead_letters and the consumer moves on.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from shortlist.common.text import printable

VERSION = 1
DISCOVERED = "jobs.discovered.v1"
ALERTS = "alerts.requested.v1"
CLOSED = "jobs.closed.v1"
TYPES = {DISCOVERED: "PostingDiscovered", ALERTS: "AlertRequested", CLOSED: "PostingClosed"}


class Poison(Exception):
    """A message that can't be read. Only `reason` goes to the log and dead_letters."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason[:500]


@dataclass(frozen=True)
class PostingDiscovered:
    posting_id: str
    source: str
    company: str
    title: str
    url: str
    location_raw: str
    departments: tuple[str, ...]
    source_published_at: datetime | None
    first_seen_at: datetime | None
    content_hash: str
    description: str
    baseline: bool


@dataclass(frozen=True)
class AlertRequested:
    alert_id: str
    user_id: int
    posting_id: str
    score: int
    matched_skills: tuple[str, ...]
    missing_skills: tuple[str, ...]
    recent: bool


@dataclass(frozen=True)
class PostingClosed:
    posting_id: str
    closed_at: datetime


Payload = PostingDiscovered | AlertRequested | PostingClosed


@dataclass(frozen=True)
class Envelope:
    event_id: str
    type: str
    occurred_at: datetime
    payload: Payload


def topic_suffix(topic: str, prefix: str) -> str:
    return topic.removeprefix(prefix)


def _uuid(value: Any, name: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise Poison(f"{name} isn't a UUID") from None


def _optional_time(value: Any, name: str) -> datetime | None:
    return None if value is None else _time(value, name)


def _time(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise Poison(f"{name} is missing")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise Poison(f"{name} isn't an ISO-8601 time") from None
    if moment.tzinfo is None:
        raise Poison(f"{name} has no time zone")
    return moment


def _text(value: Any) -> str:
    return printable(value) if isinstance(value, str) else ""


def _strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(printable(item) for item in value if isinstance(item, str))


def _int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Poison(f"{name} isn't a whole number")
    return value


def _payload(kind: str, data: dict[str, Any]) -> Payload:
    if kind == "PostingDiscovered":
        return PostingDiscovered(
            posting_id=_uuid(data.get("postingId"), "postingId"),
            source=_text(data.get("source")),
            company=_text(data.get("company")),
            title=_text(data.get("title")),
            url=_text(data.get("url")),
            location_raw=_text(data.get("locationRaw")),
            departments=_strings(data.get("departments")),
            source_published_at=_optional_time(data.get("sourcePublishedAt"), "sourcePublishedAt"),
            first_seen_at=_optional_time(data.get("firstSeenAt"), "firstSeenAt"),
            content_hash=_text(data.get("contentHash")),
            description=_text(data.get("description")),
            baseline=data.get("baseline") is True,
        )
    if kind == "AlertRequested":
        return AlertRequested(
            alert_id=_uuid(data.get("alertId"), "alertId"),
            user_id=_int(data.get("userId"), "userId"),
            posting_id=_uuid(data.get("postingId"), "postingId"),
            score=_int(data.get("score"), "score"),
            matched_skills=_strings(data.get("matchedSkills")),
            missing_skills=_strings(data.get("missingSkills")),
            recent=data.get("recent") is True,
        )
    return PostingClosed(
        posting_id=_uuid(data.get("postingId"), "postingId"),
        closed_at=_time(data.get("closedAt"), "closedAt"),
    )


def parse(suffix: str, raw: bytes | None) -> Envelope:
    """The event in `raw`, from the topic ending in `suffix`. Raises Poison."""
    expected = TYPES.get(suffix)
    if expected is None:
        raise Poison(f"not a topic Shortlist reads: {suffix[:80]}")
    if not raw:
        raise Poison(f"empty message, expected a {expected} event")
    try:
        tree = json.loads(raw)
    except ValueError:
        raise Poison(f"not JSON, expected a {expected} event") from None
    if not isinstance(tree, dict):
        raise Poison(f"not a JSON object, expected a {expected} event")
    kind = tree.get("type")
    if kind != expected:
        got = kind if isinstance(kind, str) else "no type"
        raise Poison(f"expected a {expected} event, got {got[:80]}")
    version = tree.get("version")
    if isinstance(version, bool) or version != VERSION:
        raise Poison(f"{expected} version {str(version)[:20]} on a v{VERSION} topic")
    payload = tree.get("payload")
    if not isinstance(payload, dict):
        raise Poison(f"{expected} has no payload")
    return Envelope(
        event_id=_uuid(tree.get("eventId"), "eventId"),
        type=expected,
        occurred_at=_time(tree.get("occurredAt"), "occurredAt"),
        payload=_payload(expected, payload),
    )
