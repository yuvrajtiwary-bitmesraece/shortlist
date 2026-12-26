# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Logs, errors and /status maths (spec 3.18), without a database."""

import json
import logging
import time
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from shortlist.ops import observability, status


def test_requests_get_an_id_in_the_header_and_the_logs(rf: RequestFactory) -> None:
    seen: dict[str, Any] = {}

    def view(request: HttpRequest) -> HttpResponse:
        seen.update(observability.bound())
        return HttpResponse("ok")

    middleware = observability.RequestIdMiddleware(view)
    response = middleware(rf.get("/", HTTP_X_VERCEL_ID="bom1::abcde-1765000000000-f00"))
    assert response["X-Request-Id"] == "bom1::abcde-1765000000000-f00"
    assert seen["request_id"] == "bom1::abcde-1765000000000-f00"
    assert "request_id" not in observability.bound()  # reset afterwards

    fresh = middleware(rf.get("/", HTTP_X_VERCEL_ID="no spaces allowed"))
    assert len(fresh["X-Request-Id"]) == 32


def test_log_lines_are_json() -> None:
    formatter = observability.json_formatter()
    record = logging.LogRecord(
        "shortlist.requests", logging.INFO, __file__, 1, "GET %s %s", ("jobs/", 200), None
    )
    token = observability.bind(request_id="rid-9")
    try:
        line = json.loads(formatter.format(record))
    finally:
        observability.unbind(token)
    assert line["event"] == "GET jobs/ 200" and line["request_id"] == "rid-9"
    assert line["level"] == "info" and line["logger"] == "shortlist.requests"
    assert line["timestamp"].endswith("Z") and "T" in line["timestamp"]


def test_a_logged_exception_keeps_its_traceback() -> None:
    formatter = observability.json_formatter()
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord(
            "shortlist", logging.ERROR, __file__, 1, "failed", (), sys.exc_info()
        )
    line = json.loads(formatter.format(record))
    assert line["level"] == "error" and "ValueError: boom" in line["exception"]


def test_sentry_events_lose_personal_data() -> None:
    event: dict[str, Any] = {
        "user": {"id": 3, "email": "asha@example.com"},
        "transaction": "/r/<str:token>",
        "request": {
            "url": "https://shortlist.example/r/Zx8kPq_2Lm9vTt",
            "data": {"note": "text"},
            "cookies": {"sessionid": "s"},
            "headers": {"Cookie": "s"},
            "query_string": "q=1",
        },
        "logentry": {"message": "mail to asha@example.com failed", "params": ["x"]},
        "exception": {"values": [{"value": "call +91 98765 43210 failed."}]},
        "breadcrumbs": {"values": [{"message": "GET /r/Zx8kPq_2Lm9vTt", "data": {"a": 1}}]},
    }
    out = observability.scrub(event, {})
    assert "user" not in out
    assert out["request"] == {"url": "https://shortlist.example/r/[token]"}
    assert out["transaction"] == "/r/<str:token>"  # a route pattern stays readable
    assert out["logentry"] == {"message": "mail to [email] failed"}
    assert out["exception"]["values"][0]["value"] == "call [phone] failed."
    assert out["breadcrumbs"]["values"][0] == {"message": "GET /r/[token]"}


def test_sentry_collects_nothing_personal_and_stays_off_without_a_dsn() -> None:
    from sentry_sdk.data_collection import _resolve

    resolved = _resolve(observability.DATA_COLLECTION)
    assert resolved["user_info"] is False and resolved["http_bodies"] == []
    assert resolved["cookies"]["mode"] == "off"
    assert resolved["http_headers"]["request"]["mode"] == "off"
    assert resolved["url_query_params"]["mode"] == "off"
    assert resolved["stack_frame_variables"] is False
    assert resolved["database_query_data"] is False
    assert observability.init_sentry("", release="x", environment="test") is False


def test_percentiles_are_values_that_happened() -> None:
    assert status.percentile([], 0.5) is None
    assert status.percentile([5.0], 0.95) == 5.0
    values = [10.0, 30.0, 40.0, 50.0, 60.0, 200.0]
    assert status.percentile(values, 0.5) == 40.0
    assert status.percentile(values, 0.95) == 200.0


def test_meters_and_durations() -> None:
    assert status.Meter("x", 0, 400).tone == "ok"
    assert status.Meter("x", 320, 400).tone == "warn" and status.Meter("x", 320, 400).percent == 80
    assert status.Meter("x", 450, 400).tone == "over" and status.Meter("x", 450, 400).percent == 100
    assert status.Meter("own keys", 12, 0).percent == 0
    assert status.duration_label(None) == "—"
    assert status.duration_label(42.4) == "42 s"
    assert status.duration_label(200) == "3 min 20 s"
    assert status.duration_label(3 * 3600 + 120) == "3 h 2 min"
    assert status.RunStats().failure_percent is None
    assert status.RunStats(finished=8, failed=2).failure_percent == 25.0


def test_sentry_turns_errors_into_events_and_sends_no_logs() -> None:
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    options = observability.sentry_options(
        "https://public@o0.ingest.example/1", release="abc", environment="test"
    )
    assert options["auto_enabling_integrations"] is False
    assert options["before_send"] is observability.scrub
    assert options["traces_sample_rate"] == 0.1 and options["release"] == "abc"
    kinds = {type(i) for i in options["integrations"]}
    assert kinds == {DjangoIntegration, LoggingIntegration}
    logging_integration = next(
        i for i in options["integrations"] if isinstance(i, LoggingIntegration)
    )
    assert logging_integration._logs_handler is None
    assert logging_integration._event_handler is not None
    assert logging_integration._event_handler.level == logging.ERROR


def test_sentry_events_never_carry_a_gemini_key() -> None:
    """Security audit, 2026-12-09: Google names a suspended key in its error message."""
    key = "AI" + "za" + "Sy" + "k" * 33  # built here, so no key-shaped text in the source
    masked = observability.mask_text(f"403 Consumer 'api_key:{key}' has been suspended")
    assert key not in masked and "api_key:[key]" in masked


def test_a_long_run_of_letters_is_cleaned_quickly() -> None:
    started = time.process_time()
    assert (
        observability.EMAIL.sub("[email]", "a" * 200_000 + " asha.v+x@example.com")
        == "a" * 200_000 + " [email]"
    )
    assert time.process_time() - started < 2
