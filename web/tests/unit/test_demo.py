# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Demo mode (spec 3.2): the outside-call switch, who counts as the demo, and the note a
refused request gets. The database parts are in tests/integration/test_demo.py."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.contrib.messages import get_messages
from django.contrib.messages.storage.cookie import CookieStorage
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from shortlist.accounts import demo
from shortlist.accounts.middleware import SAMPLE_PDF, DemoMiddleware, refuse
from shortlist.common import outside
from shortlist.emails import finder
from shortlist.runs import ai_client


def test_guard_only_refuses_while_blocked() -> None:
    outside.guard("Exa")  # nothing happens outside a demo request
    token = outside.block()
    try:
        assert outside.blocked()
        with pytest.raises(outside.DemoBlocked, match="Exa"):
            outside.guard("Exa")
    finally:
        outside.unblock(token)
    assert not outside.blocked()
    outside.guard("Exa")


def test_clients_refuse_before_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("nothing may be sent during a demo request")

    monkeypatch.setattr("httpx.Client.send", no_network)
    token = outside.block()
    try:
        with pytest.raises(outside.DemoBlocked):
            ai_client._post("/v1/anything", {}, 1.0)
        with pytest.raises(outside.DemoBlocked):
            finder.mail_server("northwind.example")
        with pytest.raises(outside.DemoBlocked):
            finder.web("exa-test-key", "northwind.example", "Northwind Labs")
    finally:
        outside.unblock(token)


def test_who_is_the_demo() -> None:
    assert not demo.is_demo(None)
    assert not demo.is_demo(SimpleNamespace(is_authenticated=False, email=demo.DEMO_EMAIL))
    assert not demo.is_demo(SimpleNamespace(is_authenticated=True, email="riya@example.com"))
    assert demo.is_demo(SimpleNamespace(is_authenticated=True, email=demo.DEMO_EMAIL))
    assert demo.DEMO_EMAIL.endswith(".invalid")  # can never receive mail (RFC 2606)


def test_file_name_matches_the_renderer() -> None:
    assert (
        demo._file_name("Asha Verma", company="Woodgrove Bank", role="Backend Engineer (Python)")
        == "Asha_Verma_Woodgrove_Bank_Backend_Engineer_Python.pdf"
    )


def test_scores_follow_the_fit_formula() -> None:
    """The same rule as the AI service's fit.score: a must-have counts 1, a nice-to-have
    half, proven earns it all, and a blocking knockout caps the score at 40."""
    for job in demo.JOBS:
        if "score" not in job:
            continue
        rows = [(1.0, i) for _, _, i in job["musts"]] + [(0.5, i) for _, _, i in job["nices"]]
        earned = sum(w for w, i in rows if i is not None)
        value = round(100 * earned / sum(w for w, _ in rows))
        if any(k["severity"] == "block" for k in job.get("knockouts", [])):
            value = min(value, 40)
        assert job["score"] == value, job["key"]


def test_the_sample_pdf_is_there() -> None:
    pdf = Path(settings.BASE_DIR) / "static" / SAMPLE_PDF
    assert pdf.read_bytes().startswith(b"%PDF-")


def _request(path: str = "/jobs/new", **headers: str) -> HttpRequest:
    request = RequestFactory().post(path, headers=headers)
    request._messages = CookieStorage(request)  # type: ignore[attr-defined]
    return request


def test_refused_json() -> None:
    response = refuse(_request("/ai/token"))
    assert response.status_code == 403
    assert json.loads(response.content) == {"error": demo.MESSAGE}
    assert refuse(_request(accept="application/json")).status_code == 403


def test_refused_htmx_goes_to_the_notice() -> None:
    response = refuse(_request(hx_request="true"))
    assert response.status_code == 200
    assert response["HX-Retarget"] == "#demo-notice"
    assert response["HX-Reswap"] == "innerHTML"
    assert "read-only demo" in response.content.decode()


def test_refused_form_goes_back_with_a_note() -> None:
    request = _request(referer="http://testserver/jobs/")
    response = refuse(request)
    assert response.status_code == 302
    assert response["Location"] == "http://testserver/jobs/"
    assert [m.message for m in get_messages(request)] == [demo.MESSAGE]


def test_refused_form_never_goes_to_another_site() -> None:
    response = refuse(_request(referer="https://evil.example/phish"))
    assert response.status_code == 302
    assert response["Location"] == "/jobs/"


def test_everyone_else_passes_through() -> None:
    calls: list[str] = []

    def view(request: HttpRequest) -> HttpResponse:
        calls.append(request.method or "")
        assert not outside.blocked()
        return HttpResponse("ok")

    middleware = DemoMiddleware(view)
    request = RequestFactory().post("/jobs/new")
    request.user = SimpleNamespace(is_authenticated=True, email="riya@example.com")  # type: ignore[assignment]
    assert middleware(request).status_code == 200
    assert calls == ["POST"]


def test_demo_writes_never_reach_the_view() -> None:
    def view(request: HttpRequest) -> HttpResponse:
        raise AssertionError("the view must not run")

    middleware = DemoMiddleware(view)
    request = _request(referer="http://testserver/jobs/")
    request.user = SimpleNamespace(is_authenticated=True, email=demo.DEMO_EMAIL)  # type: ignore[assignment]
    assert middleware(request).status_code == 302


def test_demo_pdf_is_the_static_sample() -> None:
    middleware = DemoMiddleware(lambda request: HttpResponse("storage"))
    request = RequestFactory().get("/resumes/0192f5a4-0000-7000-8000-000000000000/pdf")
    request.user = SimpleNamespace(is_authenticated=True, email=demo.DEMO_EMAIL)  # type: ignore[assignment]
    response = middleware(request)
    assert response.status_code == 302
    assert response["Location"].endswith(SAMPLE_PDF)
