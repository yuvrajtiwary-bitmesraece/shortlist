# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Signing in from an app's built-in browser, and forms sent with an old CSRF token.
None of these touch the database."""

import pytest
from django.test import Client

from shortlist.accounts.browsers import in_app_browser

LINKEDIN_ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; SM-S918B Build/UP1A.231005.007; wv) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/131.0.6778.135 Mobile Safari/537.36 "
    "[LinkedInApp]/9.31.170"
)
LINKEDIN_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 [LinkedInApp]/9.30.5"
)
INSTAGRAM_ANDROID = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/130.0.0.0 Mobile Safari/537.36 Instagram 350.0.0.38.104 Android"
)
FACEBOOK_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 [FBAN/FBIOS;FBAV/480.0.0.38.108;FBBV/123]"
)
ANY_ANDROID_WEBVIEW = (
    "Mozilla/5.0 (Linux; Android 12; RMX3085; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36"
)
CHROME_ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Mobile Safari/537.36"
)
SAFARI_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
CHROME_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
CHROME_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@pytest.mark.parametrize(
    ("agent", "app", "android"),
    [
        (LINKEDIN_ANDROID, "LinkedIn", True),
        (LINKEDIN_IOS, "LinkedIn", False),
        (INSTAGRAM_ANDROID, "Instagram", True),
        (FACEBOOK_IOS, "Facebook", False),
        (ANY_ANDROID_WEBVIEW, "", True),
    ],
)
def test_apps_built_in_browsers_are_recognised(agent: str, app: str, android: bool) -> None:
    found = in_app_browser(agent)
    assert found is not None
    assert (found.app, found.android) == (app, android)


@pytest.mark.parametrize("agent", [CHROME_ANDROID, SAFARI_IOS, CHROME_IOS, CHROME_DESKTOP, ""])
def test_real_browsers_are_left_alone(agent: str) -> None:
    assert in_app_browser(agent) is None


def test_inside_linkedin_the_sign_in_box_says_how_to_get_out(client: Client) -> None:
    body = client.get("/?next=/jobs/", HTTP_USER_AGENT=LINKEDIN_ANDROID).content.decode()
    assert "Open this page in your browser to sign in" in body
    assert "inside LinkedIn's built-in browser" in body
    assert (
        'href="intent://testserver/?next=/jobs/#Intent;scheme=https;package=com.android.chrome;end"'
        in body
    )
    assert 'data-action="copy-page-link"' in body
    # Still there, in case the guess is wrong, but no longer the big button.
    assert 'action="/accounts/google/login/?next=%2Fjobs%2F"' in body
    assert "Try signing in here anyway" in body
    assert ">Sign in with Google<" not in body


def test_on_an_iphone_there_is_no_android_link(client: Client) -> None:
    body = client.get("/", HTTP_USER_AGENT=LINKEDIN_IOS).content.decode()
    assert "Open this page in your browser to sign in" in body
    assert "intent://" not in body


def test_a_real_browser_gets_the_plain_button(client: Client) -> None:
    body = client.get("/", HTTP_USER_AGENT=CHROME_ANDROID).content.decode()
    assert ">Sign in with Google<" in body
    assert "inapp-note" not in body


def test_an_old_csrf_token_gets_a_page_that_says_what_to_do() -> None:
    client = Client(enforce_csrf_checks=True)
    response = client.post("/demo", HTTP_REFERER="http://testserver/jobs/")
    assert response.status_code == 403
    body = response.content.decode()
    assert "That page was out of date" in body
    assert 'href="http://testserver/jobs/"' in body


def test_an_old_csrf_token_never_sends_you_to_another_site() -> None:
    client = Client(enforce_csrf_checks=True)
    response = client.post("/demo", HTTP_REFERER="https://evil.example/")
    assert response.status_code == 403
    assert 'href="/"' in response.content.decode()


def test_an_htmx_request_with_an_old_token_reloads_its_page() -> None:
    client = Client(enforce_csrf_checks=True)
    response = client.post("/demo", HTTP_HX_REQUEST="true")
    assert response.status_code == 403
    assert response["HX-Refresh"] == "true"
