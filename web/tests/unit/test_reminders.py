# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Reminders (tracker/webpush.py, tracker/reminders.py): Web Push encryption checked
against RFC 8291's worked example, the VAPID signature, which push services may be
called, what each push service reply means, when a reminder is due, and what the
notification and the email say."""

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from uuid import UUID

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.template.loader import render_to_string
from django.test import override_settings

from shortlist.tracker import reminders, webpush
from shortlist.tracker.todo import Todo

# RFC 8291 section 5 and appendix A.
PLAINTEXT = "V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24"
AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
AS_PUBLIC = (
    "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
)
UA_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
SALT = "DGv6ra1nlYgDCS1FRnbzlw"
HEADER = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYW"
    "AmS6TlzAC8wEqKK6PBru3jl7A8"
)
CIPHERTEXT = "8pfeW0KbunFT06SuDKoJH9Ql87S1QUrdirN6GcG7sFz1y1sqLgVi1VhjVkHsUoEsbI_0LpXMuGvnzQ"

FCM = "https://fcm.googleapis.com/fcm/send/abc123"
NOW = datetime(2026, 12, 10, 5, 30, tzinfo=UTC)


def server_key() -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(
        int.from_bytes(webpush.b64decode(AS_PRIVATE), "big"), ec.SECP256R1()
    )


def item(kind: str = "apply", key: str = "apply:1", age: timedelta = timedelta(hours=2)) -> Todo:
    return Todo(
        kind,
        f"Apply to Globex ({key})",
        "Backend Engineer · ready today.",
        "/jobs/x",
        NOW - age,
        key,
    )


# --- Encryption and signing ---


def test_encryption_matches_rfc_8291() -> None:
    body = webpush.encrypt(
        webpush.b64decode(PLAINTEXT),
        UA_PUBLIC,
        AUTH,
        server_key=server_key(),
        salt=webpush.b64decode(SALT),
    )
    assert body == webpush.b64decode(HEADER) + webpush.b64decode(CIPHERTEXT)


def test_each_message_gets_a_fresh_key_and_salt() -> None:
    one = webpush.encrypt(b"hello", UA_PUBLIC, AUTH)
    two = webpush.encrypt(b"hello", UA_PUBLIC, AUTH)
    assert one[:16] != two[:16] and one[21:86] != two[21:86]


@override_settings(VAPID_PRIVATE_KEY=AS_PRIVATE, WEB_BASE_URL="https://shortlist.example")
def test_vapid_signature() -> None:
    assert webpush.available() and webpush.public_key() == AS_PUBLIC
    header = webpush.vapid_header(FCM, now=time.time())
    token = header.split("t=")[1].split(",")[0]
    assert header.endswith(f"k={AS_PUBLIC}")
    claims = jwt.decode(
        token,
        server_key().public_key(),
        algorithms=["ES256"],
        audience="https://fcm.googleapis.com",
    )
    assert claims["sub"] == "https://shortlist.example"
    assert 0 < claims["exp"] - time.time() <= 24 * 3600


@override_settings(VAPID_PRIVATE_KEY="")
def test_no_key_means_no_notifications() -> None:
    assert not webpush.available() and webpush.public_key() == ""


@override_settings(VAPID_PRIVATE_KEY="not a key")
def test_a_broken_key_means_no_notifications() -> None:
    assert not webpush.available()


@pytest.mark.parametrize(
    ("endpoint", "ok"),
    [
        (FCM, True),
        ("https://updates.push.services.mozilla.com/wpush/v2/gAAA", True),
        ("https://web.push.apple.com/QGu", True),
        ("https://wns2-pn1p.notify.windows.com/w/?token=x", True),
        ("http://fcm.googleapis.com/fcm/send/abc", False),
        ("https://fcm.googleapis.com:8443/fcm/send/abc", False),
        ("https://fcm.googleapis.com.evil.example/x", False),
        ("https://evil.example/notify.windows.com", False),
        ("https://localhost/x", False),
        ("https://169.254.169.254/latest", False),
        ("not a url", False),
    ],
)
def test_only_push_services_are_called(endpoint: str, ok: bool) -> None:
    assert webpush.allowed_endpoint(endpoint) is ok


@pytest.mark.parametrize(
    "endpoint",
    [
        FCM,
        "https://updates.push.services.mozilla.com/wpush/v2/gAAAAABl-x_Y=",
        "https://wns2-par02p.notify.windows.com/w/?token=BQYAAAB%2bA%2fx%3d%3d",
        "https://fcm.googleapis.com/fcm/send/a%20b",
    ],
)
def test_the_address_is_rebuilt_unchanged(endpoint: str) -> None:
    assert str(webpush.target(endpoint)) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://evil.example.notify.windows.com/x",  # one label only before the ending
        "https://-bad.notify.windows.com/x",
        "https://notify.windows.com/x",
        "https://user:pw@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:99999/x",
        "https://[::1]/x",
    ],
)
def test_odd_hosts_are_refused(endpoint: str) -> None:
    assert webpush.target(endpoint) is None


def test_the_host_sent_to_is_shortlists_own() -> None:
    url = webpush.target("https://FCM.googleapis.com:443/fcm/send/abc")
    assert url is not None and url.host == "fcm.googleapis.com" and url.port is None


# --- Sending ---


@override_settings(VAPID_PRIVATE_KEY=AS_PRIVATE)
@pytest.mark.parametrize(
    ("status", "result"),
    [(201, webpush.SENT), (410, webpush.GONE), (404, webpush.GONE), (429, webpush.FAILED)],
)
def test_what_a_push_service_reply_means(status: int, result: str) -> None:
    message = webpush.Message("Shortlist", "Apply to Globex", "/jobs/x")
    with respx.mock() as mock, httpx.Client() as client:
        route = mock.post(FCM).respond(status)
        assert webpush.send(client, FCM, UA_PUBLIC, AUTH, message) == result
    sent = route.calls.last.request
    assert sent.headers["Content-Encoding"] == "aes128gcm"
    assert sent.headers["TTL"] == str(webpush.TTL_S)
    assert sent.headers["Authorization"].startswith("vapid t=")
    assert len(sent.content) > 86 + 16  # header, then the encrypted message and its tag


@override_settings(VAPID_PRIVATE_KEY=AS_PRIVATE)
def test_a_network_error_is_tried_again_another_day() -> None:
    message = webpush.Message("Shortlist", "x", "/")
    with respx.mock() as mock, httpx.Client() as client:
        mock.post(FCM).mock(side_effect=httpx.ConnectTimeout("slow"))
        assert webpush.send(client, FCM, UA_PUBLIC, AUTH, message) == webpush.FAILED


@override_settings(VAPID_PRIVATE_KEY=AS_PRIVATE)
def test_bad_addresses_and_keys_are_dropped_without_a_request() -> None:
    message = webpush.Message("Shortlist", "x", "/")
    with respx.mock(assert_all_called=False) as mock, httpx.Client() as client:
        route = mock.route()
        assert webpush.send(client, "https://evil.example/x", UA_PUBLIC, AUTH, message) == "gone"
        assert webpush.send(client, FCM, "AAAA", AUTH, message) == "gone"
    assert not route.called


def test_the_message_only_links_inside_shortlist() -> None:
    assert b'"url": "/"' in webpush.Message("t", "b", "https://evil.example").payload()
    assert b'"url": "/jobs/x"' in webpush.Message("t", "b", "/jobs/x").payload()


# --- When ---


def test_nothing_waiting_nothing_sent() -> None:
    assert not reminders.should_send([], [], None, NOW)


def test_the_first_reminder_and_something_new() -> None:
    assert reminders.should_send([item()], [], None, NOW)
    two_days_ago = NOW - timedelta(days=2)
    assert reminders.should_send([item(), item(key="check:2")], ["apply:1"], two_days_ago, NOW)


def test_the_same_things_wait_three_days() -> None:
    items = [item()]
    assert not reminders.should_send(items, ["apply:1"], NOW - timedelta(days=1), NOW)
    assert not reminders.should_send(items, ["apply:1"], NOW - timedelta(days=2), NOW)
    assert reminders.should_send(items, ["apply:1"], NOW - timedelta(days=3), NOW)
    # The cron comes at any minute of its hour: earlier in it on day 3 is still day 3.
    early = NOW - timedelta(days=3) + timedelta(minutes=59)
    assert reminders.should_send(items, ["apply:1"], early, NOW)


def test_old_things_stop_repeating() -> None:
    stale = [item(age=timedelta(days=15))]
    assert not reminders.should_send(stale, ["apply:1"], NOW - timedelta(days=5), NOW)


def test_never_twice_in_a_day() -> None:
    assert not reminders.should_send([item(key="new:1")], [], NOW - timedelta(hours=3), NOW)


# --- What ---


def test_the_notification_text() -> None:
    one = reminders.push_message([item()])
    assert one.title == "Shortlist: 1 thing is waiting on you" and one.url == "/jobs/x"
    many = reminders.push_message([item(key=f"apply:{n}") for n in range(5)])
    assert many.title == "Shortlist: 5 things are waiting on you" and many.url == "/"
    assert many.body.endswith(" · and 2 more")


@override_settings(
    WEB_BASE_URL="https://shortlist.example", REMINDER_EMAIL_ADDRESS="shortlist.app@gmail.com"
)
def test_the_email() -> None:
    user = NS(pk=UUID(int=7), email="asha@example.com", first_name="")
    items = [item(), item(key="check:2")]
    message = reminders.email_message(user, items, name="Asha")
    assert message.subject == "2 things are waiting on you"
    assert message.to == ["asha@example.com"]
    assert message.from_email == "Shortlist Reminders <shortlist.app@gmail.com>"
    stop = message.extra_headers["List-Unsubscribe"]
    assert stop.startswith("<https://shortlist.example/reminders/stop/")
    assert message.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "Hi Asha," in message.body and "https://shortlist.example/jobs/x" in message.body
    assert stop.strip("<>") in message.body
    html = str(message.alternatives[0][0])
    assert "Apply to Globex (apply:1)" in html and stop.strip("<>") in html


@override_settings(WEB_BASE_URL="https://shortlist.example", REMINDER_EMAIL_ADDRESS="a@gmail.com")
def test_titles_are_escaped_in_the_html_email() -> None:
    user = NS(pk=UUID(int=7), email="asha@example.com", first_name="")
    evil = Todo("apply", "Apply to <b>Evil</b>", "x", "/jobs/x", NOW, "apply:9")
    html = str(reminders.email_message(user, [evil], name="").alternatives[0][0])
    assert "<b>Evil</b>" not in html and "&lt;b&gt;Evil&lt;/b&gt;" in html


def test_the_service_worker_shows_and_opens_notifications() -> None:
    script = (settings.BASE_DIR / "static" / "sw.js").read_text(encoding="utf-8")
    assert "showNotification" in script and "notificationclick" in script
    # A plain static file (the CDN serves it), so no template tags and a real icon path.
    assert "{%" not in script and '"/static/img/brand/icon-192.png"' in script
    assert (settings.BASE_DIR / "static" / "img" / "brand" / "icon-192.png").is_file()


# --- The Settings card ---


def card(**reminders_: object) -> str:
    base = {
        "push_key": AS_PUBLIC,
        "devices": 0,
        "email_available": True,
        "email_on": True,
        "email": "asha@example.com",
    }
    return render_to_string("tracker/_reminders.html", {"reminders": {**base, **reminders_}})


def test_the_card_hands_the_key_to_the_browser() -> None:
    html = card(devices=2)
    assert f'data-push-key="{AS_PUBLIC}"' in html
    assert 'data-subscribe-url="/reminders/push"' in html
    assert html.count(" hidden>") >= 3  # the buttons wait for push.js
    assert "On for 2 devices in all." in html
    assert "style=" not in html  # CSP: no inline styles


def test_without_a_key_notifications_say_so() -> None:
    html = card(push_key="")
    assert "Not set up on this site yet" in html and "data-push-on" not in html


def test_the_email_row() -> None:
    on = card()
    assert "On · to" in on and "asha@example.com" in on
    assert 'value="test"' in on and 'value="off"' in on
    off = card(email_on=False)
    assert 'value="on"' in off and 'value="test"' not in off
    missing = card(email_available=False)
    assert missing.count("Not set up on this site yet") == 1 and "hx-post" not in missing
