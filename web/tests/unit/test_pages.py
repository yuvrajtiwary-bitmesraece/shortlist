# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Pages anonymous visitors see. None of these touch the database."""

import pytest
from django.test import Client, RequestFactory
from django.urls import resolve

from shortlist.accounts.context import nav, wake_ai


def test_home_offers_google_sign_in(client: Client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Sign in with Google" in body
    assert 'action="/accounts/google/login/"' in body
    assert 'method="post"' in body


def test_home_has_a_link_preview_with_an_absolute_image(client: Client) -> None:
    body = client.get("/").content.decode()
    assert '<meta property="og:title" content="Shortlist' in body
    assert '<meta property="og:url" content="http://testserver/">' in body
    assert '<meta property="og:image" content="http://testserver/static/img/og.png' in body
    assert '<meta name="twitter:card" content="summary_large_image">' in body


def test_login_page_has_no_password_field(client: Client) -> None:
    response = client.get("/accounts/login/")
    assert response.status_code == 200
    body = response.content.decode()
    assert 'type="password"' not in body
    assert "Sign in with Google" in body


def test_sign_up_and_password_pages_do_not_exist(client: Client) -> None:
    for url in ("/accounts/signup/", "/accounts/password/reset/", "/accounts/password/change/"):
        assert client.get(url).status_code == 404, url


def test_security_headers(client: Client) -> None:
    response = client.get("/")
    csp = response["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self' https://accounts.google.com" in csp
    assert "connect-src 'self' http://localhost:8001" in csp
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert response["X-Content-Type-Options"] == "nosniff"


def test_pages_use_no_inline_scripts(client: Client) -> None:
    body = client.get("/").content.decode()
    # Every <script> tag must load a file from our own origin.
    for chunk in body.split("<script")[1:]:
        assert 'src="/static/' in chunk.split(">")[0]


def test_server_timing_header(client: Client) -> None:
    header = client.get("/")["Server-Timing"]
    assert header.startswith("db;dur=")
    assert "total;dur=" in header


def test_ai_token_needs_sign_in(client: Client) -> None:
    response = client.post("/ai/token")
    assert response.status_code == 401
    assert response.json() == {"error": "Sign in first."}


def test_ai_token_is_post_only(client: Client) -> None:
    assert client.get("/ai/token").status_code == 405


def test_friendly_404(client: Client) -> None:
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "Page not found" in response.content.decode()


def test_the_header_marks_the_section_a_page_belongs_to() -> None:
    def section(path: str) -> str:
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        return nav(request)["nav_section"]

    assert section("/jobs/") == "jobs"
    assert section("/jobs/new") == "jobs"
    assert section("/applications") == "applications"
    assert section("/settings") == "settings"
    assert section("/keys/gemini") == "settings"
    assert section("/privacy") == ""
    assert nav(RequestFactory().get("/"))["nav_section"] == ""  # no match resolved


def _footer(body: str) -> str:
    return body.split('<footer class="site-footer">', 1)[1].split("</footer>", 1)[0]


def test_footer_links_the_family_and_opens_other_sites_safely(client: Client) -> None:
    footer = _footer(client.get("/").content.decode())
    for site in (
        "https://earlybird-22ht.onrender.com/",
        "https://ai-mock-interview-dev2.vercel.app/",
    ):
        assert f'href="{site}"' in footer
    for chunk in footer.split("<a ")[1:]:
        tag = chunk.split(">", 1)[0]
        if 'href="https://' in tag:
            assert 'target="_blank" rel="noopener noreferrer"' in tag, tag
    assert "How it works" in footer
    assert "/jobs/" not in footer  # signed-out visitors get no app links


def test_footer_shows_app_links_when_signed_in() -> None:
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    user = SimpleNamespace(is_authenticated=True, email="asha@example.com")
    footer = render_to_string("includes/site_footer.html", {"user": user})
    assert 'href="/jobs/"' in footer
    assert "Signed in as asha@example.com" in footer
    assert "How it works" not in footer


def test_the_demo_never_wakes_the_ai_service(monkeypatch: pytest.MonkeyPatch) -> None:
    request = RequestFactory().get("/jobs/new/")
    assert wake_ai(request) == {"wake_ai_url": "http://ai.test"}
    monkeypatch.setattr("shortlist.accounts.demo.is_demo", lambda user: True)
    assert wake_ai(request) == {"wake_ai_url": ""}
