# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The signed-out landing page as a file on the CDN (2026-12-25): it works before, and
without, the request that swaps the real sign-in and demo forms in."""

import re
from pathlib import Path

import pytest
from django.core.management import call_command
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.test import Client, RequestFactory, override_settings

from shortlist.accounts.views import demo_start
from shortlist.common.management.commands.build_landing import landing_html

from .test_signin_browsers import LINKEDIN_ANDROID

HOST = "tryshortlist.vercel.app"


@pytest.fixture
def page() -> str:
    with override_settings(ALLOWED_HOSTS=[HOST]):
        return landing_html(HOST)


def test_nothing_in_the_file_belongs_to_one_visitor(page: str) -> None:
    assert "csrfmiddlewaretoken" not in page
    assert "<form" not in page
    assert '"X-CSRFToken": ""' in page
    assert f'<meta property="og:url" content="https://{HOST}/">' in page
    assert f'content="https://{HOST}/static/img/og.png' in page


def test_the_buttons_work_without_the_second_request(page: str, client: Client) -> None:
    assert page.count('<a href="/accounts/login/" class="btn btn-primary">Sign in with Google') == 2
    assert page.count('<a href="/demo"') == 2  # the button and the footer
    for url in ("/accounts/login/", "/demo"):
        reply = client.get(url)
        assert reply.status_code == 200
        assert 'method="post"' in reply.content.decode()


def test_the_page_asks_for_the_forms_once_it_has_loaded(page: str) -> None:
    assert 'hx-get="/landing/actions" hx-trigger="load" data-optional' in page
    assert 'id="landing-close"' in page


def test_the_forms_bring_a_csrf_cookie_that_works() -> None:
    reply = Client().get("/landing/actions", headers={"HX-Request": "true"})
    body = reply.content.decode()
    assert 'id="landing-close" hx-swap-oob="innerHTML"' in body
    assert body.count('action="/accounts/google/login/"') == 2
    assert 'action="/demo"' in body
    assert "no-store" in reply["Cache-Control"]
    token = re.search(r'name="csrfmiddlewaretoken" value="(\w+)"', body)
    assert token and "csrftoken" in reply.cookies
    form = RequestFactory().post("/demo", {"csrfmiddlewaretoken": token[1]})
    form.COOKIES["csrftoken"] = reply.cookies["csrftoken"].value
    check = CsrfViewMiddleware(lambda request: HttpResponse())
    check.process_request(form)
    assert check.process_view(form, demo_start, (), {}) is None  # None: accepted


def test_inside_an_app_the_note_opens_the_landing_page_not_the_part() -> None:
    body = Client().get("/landing/actions", HTTP_USER_AGENT=LINKEDIN_ANDROID).content.decode()
    assert 'href="intent://testserver/#Intent;scheme=https;' in body


@override_settings(DEMO_ENABLED=False)
def test_no_demo_button_when_the_demo_is_off(client: Client) -> None:
    assert "/demo" not in landing_html("localhost")
    assert "/demo" not in client.get("/landing/actions").content.decode()


def test_the_rest_of_the_page_is_the_one_django_serves(page: str, client: Client) -> None:
    def words(html: str) -> list[str]:
        return re.sub(r"<[^>]+>|\s+", " ", html.split("<body", 1)[1]).split()

    # From the first line on: before it, <body> carries the visitor's token.
    built, served = (words(html) for html in (page, client.get("/").content.decode()))
    assert built[built.index("Skip") :] == served[served.index("Skip") :]


def test_the_build_writes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "static").mkdir()
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", HOST)
    with override_settings(BASE_DIR=tmp_path, ALLOWED_HOSTS=[HOST]):
        call_command("build_landing")
    written = (tmp_path / "static" / "landing.html").read_text(encoding="utf-8")
    assert written.startswith("<!DOCTYPE html>")
    assert "SPDX" not in written
    assert "Wrote" in capsys.readouterr().out
