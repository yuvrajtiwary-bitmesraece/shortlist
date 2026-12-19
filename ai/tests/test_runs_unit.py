# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Run streaming helpers and the run/job endpoints' auth (no database)."""

import json
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from shortlist_ai.graphs.application.fit import FitCheck
from shortlist_ai.llm import FakeLLM
from shortlist_ai.runs.runner import CountingLLM, sse

from .conftest import bearer, make_token, service_headers

JOB = {"job_id": "0193a0b4-7a51-7cc0-8000-000000000001"}


def test_sse_frames_are_single_line_json_with_an_id() -> None:
    frame = sse("progress", {"message": "line one\nline two", "data": {"x": "é"}}, 7)
    assert frame.endswith("\n\n")
    lines = frame.rstrip("\n").split("\n")
    assert lines[:2] == ["id: 7", "event: progress"]
    assert len(lines) == 3 and lines[2].startswith("data: ")
    assert json.loads(lines[2][6:])["message"] == "line one\nline two"
    assert "id:" not in sse("run", {"run_id": "x"})


async def test_counting_llm_counts_calls() -> None:
    reply: dict[str, Any] = {"requirements": [], "summary": "s", "recommendation": "skip"}
    llm = CountingLLM(FakeLLM({"fit_check": [reply, reply]}))
    for _ in range(2):
        await llm.structured("fit_check", FitCheck, "s", "u", max_output_tokens=10)
    assert llm.usage.llm_calls == 2


def test_runs_need_a_user_token(client: TestClient) -> None:
    assert client.post("/v1/runs", json=JOB).status_code == 401
    assert client.post("/v1/runs", json=JOB, headers=service_headers()).status_code == 403


def test_runs_without_a_database_say_so(client: TestClient) -> None:
    response = client.post("/v1/runs", json=JOB, headers=bearer(make_token()))
    assert response.status_code == 503


def test_resume_only_takes_yes_or_no(app: FastAPI, client: TestClient) -> None:
    app.state.db = object()  # never reached: the body is rejected first
    run = "0193a0b4-7a51-7cc0-8000-000000000002"
    response = client.post(
        f"/v1/runs/{run}/resume", json={"decision": "maybe"}, headers=bearer(make_token())
    )
    assert response.status_code == 422


def test_resume_rejects_a_malformed_review(app: FastAPI, client: TestClient) -> None:
    app.state.db = object()  # never reached: the body is rejected first
    run = "0193a0b4-7a51-7cc0-8000-000000000002"
    for review in (
        {"decisions": {"b1": {"action": "rewrite"}}},
        {"decisions": {"b1": {"action": "edit", "text": "x" * 1001}}},
        {"decisions": {}, "approve": True},
    ):
        response = client.post(
            f"/v1/runs/{run}/resume", json={"review": review}, headers=bearer(make_token())
        )
        assert response.status_code == 422, review


def test_job_parse_is_for_the_web_service_only(client: TestClient) -> None:
    body = {**JOB, "user_id": "0193a0b4-7a51-7cc0-8000-000000000003"}
    assert client.post("/v1/jobs/parse", json=body, headers=bearer(make_token())).status_code == 403
    assert client.post("/v1/jobs/parse", json=body, headers=service_headers()).status_code == 503


def test_browser_preflight_for_runs_is_allowed(client: TestClient) -> None:
    response = client.options(
        "/v1/runs",
        headers={
            "Origin": "https://shortlist-test.vercel.app",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://shortlist-test.vercel.app"
