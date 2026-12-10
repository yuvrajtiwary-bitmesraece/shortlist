# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The Exa client (delta 2026-12-08): the request, errors as kinds with safe messages,
and logs that carry the shape of an answer but nobody's details."""

import json
import logging
from typing import Any

import httpx
import pytest
import respx

from shortlist.referrers import exa

KEY = "exa-test-key-not-real"
NAME = "Asha Fixturename"


def answer(**extra: Any) -> dict[str, Any]:
    return {
        "results": [
            {
                "url": "https://www.linkedin.com/in/asha-fixture",
                "title": f"{NAME} - SDE - Northwind Labs | LinkedIn",
                "entities": [
                    {
                        "type": "person",
                        "properties": {
                            "name": NAME,
                            "workHistory": [
                                {
                                    "company": {"name": "Northwind Labs"},
                                    "dates": {"from": "2021-03"},
                                }
                            ],
                            "educationHistory": [{"institution": {"name": "BIT Mesra"}}],
                        },
                    }
                ],
            },
            "not a result",
        ],
        "costDollars": {"total": 0.017},
        **extra,
    }


def test_a_people_search_sends_the_key_in_a_header_and_reads_the_cost(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="shortlist.referrers.exa")
    with respx.mock() as mock:
        route = mock.post(exa.URL).respond(json=answer())
        found = exa.search(KEY, "engineers at Northwind Labs", num_results=10, highlight="studied")
    request = route.calls.last.request
    assert request.headers["x-api-key"] == KEY
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert body == {
        "query": "engineers at Northwind Labs",
        "type": "auto",
        "category": "people",
        "numResults": 10,
        "contents": {"highlights": {"query": "studied", "maxCharacters": 500}},
    }
    assert len(found.results) == 1 and found.cost_usd == pytest.approx(0.017)
    logged = caplog.text
    assert "results=1 person=1 work=1 school=1" in logged and "hosts=linkedin.com" in logged
    assert "dates=9999-99,None" in logged
    assert NAME not in logged and "Northwind" not in logged and "Mesra" not in logged


def test_no_highlights_unless_asked() -> None:
    with respx.mock() as mock:
        route = mock.post(exa.URL).respond(json={"results": []})
        found = exa.search(KEY, "q")
    assert "contents" not in json.loads(route.calls.last.request.content)
    assert found.results == [] and found.cost_usd == 0.0


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, exa.INVALID),
        (403, exa.INVALID),
        (402, exa.OUT_OF_CREDITS),
        (429, exa.BUSY),
        (500, exa.UNAVAILABLE),
        (400, exa.UNAVAILABLE),
    ],
)
def test_errors_become_kinds_and_log_no_key(
    status: int, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "1b2c3d4e-0000-4000-8000-123456789abc"
    with respx.mock() as mock:
        mock.post(exa.URL).respond(status, json={"error": f"bad key {secret}"})
        with pytest.raises(exa.ExaError) as raised:
            exa.search(KEY, "q")
    assert raised.value.kind == kind and raised.value.message == exa.MESSAGES[kind]
    assert f"status={status}" in caplog.text
    assert secret not in caplog.text and KEY not in caplog.text


def test_a_timeout_or_garbage_is_unavailable() -> None:
    with respx.mock() as mock:
        mock.post(exa.URL).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(exa.ExaError) as slow:
            exa.search(KEY, "q")
        mock.post(exa.URL).respond(200, text="<html>")
        with pytest.raises(exa.ExaError) as garbage:
            exa.search(KEY, "q")
    assert slow.value.kind == garbage.value.kind == exa.UNAVAILABLE


def test_result_counts_are_checked() -> None:
    with pytest.raises(ValueError):
        exa.search(KEY, "q", num_results=0)
    with pytest.raises(ValueError):
        exa.search(KEY, "q", num_results=exa.MAX_RESULTS + 1)
