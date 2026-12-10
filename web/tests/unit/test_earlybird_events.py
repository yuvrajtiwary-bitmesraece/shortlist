# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird's Kafka events (spec 3.14, 9: the envelope mapper on EarlyBird fixtures).
The fixtures have EarlyBird's exact shape (its records, commit ef02fac), with made-up
ids and an invented company."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from shortlist.integrations.earlybird import events

FIXTURES = Path(__file__).parent.parent / "fixtures" / "earlybird"


def raw(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def tree(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(raw(name))
    return data


def test_posting_discovered() -> None:
    event = events.parse(events.DISCOVERED, raw("posting_discovered"))
    assert event.type == "PostingDiscovered"
    assert event.event_id == "0193f0a1-7c2e-7a10-9d2b-3c4d5e6f7a81"
    posting = event.payload
    assert isinstance(posting, events.PostingDiscovered)
    assert posting.posting_id == "0193f0a1-5b11-7f42-8c0e-112233445566"
    assert posting.title == "Software Engineer, Backend (New Grad)"
    assert posting.company == "ExampleCorp" and posting.location_raw == "Bengaluru, India"
    assert posting.url.startswith("https://job-boards.greenhouse.io/")
    assert posting.departments == ("Engineering",) and posting.baseline is False
    assert posting.source_published_at == datetime(2026, 12, 4, 10, tzinfo=UTC)
    assert "Django" in posting.description


def test_alert_requested() -> None:
    event = events.parse(events.ALERTS, raw("alert_requested"))
    alert = event.payload
    assert isinstance(alert, events.AlertRequested)
    assert alert.user_id == 4242 and alert.score == 82
    assert alert.posting_id == "0193f0a1-5b11-7f42-8c0e-112233445566"
    assert alert.matched_skills == ("python", "django", "postgresql")
    assert alert.missing_skills == ("kafka",) and alert.recent is False


def test_posting_closed() -> None:
    event = events.parse(events.CLOSED, raw("posting_closed"))
    closed = event.payload
    assert isinstance(closed, events.PostingClosed)
    assert closed.closed_at == datetime(2026, 12, 9, 6, tzinfo=UTC)


def test_unknown_fields_are_ignored_and_java_nanoseconds_read() -> None:
    data = tree("posting_closed")
    data["newField"] = {"anything": True}
    data["payload"]["reason"] = "filled"
    data["occurredAt"] = "2026-12-09T06:00:02.120004789Z"
    event = events.parse(events.CLOSED, json.dumps(data).encode())
    assert event.occurred_at.microsecond == 120004


def _poison(suffix: str, value: bytes | None) -> str:
    with pytest.raises(events.Poison) as caught:
        events.parse(suffix, value)
    return caught.value.reason


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            lambda d: d.update(type="PostingClosed"),
            "expected a AlertRequested event, got PostingClosed",
        ),
        (lambda d: d.update(version=2), "AlertRequested version 2 on a v1 topic"),
        (lambda d: d.update(version=True), "AlertRequested version True on a v1 topic"),
        (lambda d: d.pop("payload"), "AlertRequested has no payload"),
        (lambda d: d["payload"].update(userId="4242"), "userId isn't a whole number"),
        (lambda d: d["payload"].update(postingId="not-a-uuid"), "postingId isn't a UUID"),
        (lambda d: d["payload"].pop("alertId"), "alertId isn't a UUID"),
        (lambda d: d.update(occurredAt="yesterday"), "occurredAt isn't an ISO-8601 time"),
        (lambda d: d.update(occurredAt="2026-12-05T04:12:31"), "occurredAt has no time zone"),
    ],
)
def test_broken_events_are_poison(change: Any, reason: str) -> None:
    data = tree("alert_requested")
    change(data)
    assert _poison(events.ALERTS, json.dumps(data).encode()) == reason


def test_not_json_empty_and_wrong_topics_are_poison() -> None:
    assert _poison(events.ALERTS, b"\x00\x01binary") == "not JSON, expected a AlertRequested event"
    assert _poison(events.ALERTS, b"") == "empty message, expected a AlertRequested event"
    assert _poison(events.ALERTS, None) == "empty message, expected a AlertRequested event"
    assert _poison(events.ALERTS, b"[1, 2]").startswith("not a JSON object")
    assert _poison("jobs.enriched.v1", raw("posting_discovered")).startswith("not a topic")


def test_the_topic_prefix_comes_off() -> None:
    assert events.topic_suffix("eb.jobs.closed.v1", "eb.") == events.CLOSED
