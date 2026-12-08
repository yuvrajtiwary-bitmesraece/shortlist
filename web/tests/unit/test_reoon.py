"""Reoon (delta 2026-12-08), without a database: the client's answers and errors (Reoon
mocked with respx), what each answer tells the user, which addresses get a Check
button, and the form a mail server accepted giving a pattern."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.common import outside
from shortlist.emails import cards, checks, finder, reoon
from shortlist.emails.models import CompanyMail, EmailContact

KEY = "reoon-test-key-not-real"
EMAIL = "asha.verma@northwind.example"
POWER = {
    "email": EMAIL,
    "status": "safe",
    "overall_score": 98,
    "is_safe_to_send": True,
    "is_catch_all": False,
    "is_deliverable": True,
    "verification_mode": "power",
}


def test_a_power_check_sends_the_address_key_and_mode() -> None:
    with respx.mock:
        route = respx.get(reoon.VERIFY_URL).respond(json=POWER)
        verdict = reoon.verify(KEY, EMAIL)
    asked = parse_qs(urlsplit(str(route.calls.last.request.url)).query)
    assert asked == {"email": [EMAIL], "key": [KEY], "mode": ["power"]}
    assert verdict == reoon.Verdict("safe") and verdict.exists and not verdict.missing


@pytest.mark.parametrize(
    ("answer", "status", "catch_all", "missing"),
    [
        ({"status": "invalid"}, "invalid", False, True),
        ({"status": "disabled"}, "disabled", False, True),
        ({"status": "catch_all", "is_catch_all": True}, "catch_all", True, False),
        ({"status": "unknown", "is_catch_all": True}, "unknown", True, False),
        ({"status": "something_new"}, "unknown", False, False),
        ({"status": "SAFE"}, "safe", False, False),
    ],
)
def test_what_the_mail_server_said(
    answer: dict[str, object], status: str, catch_all: bool, missing: bool
) -> None:
    with respx.mock:
        respx.get(reoon.VERIFY_URL).respond(json={"email": EMAIL, **answer})
        verdict = reoon.verify(KEY, EMAIL)
    assert (verdict.status, verdict.catch_all, verdict.missing) == (status, catch_all, missing)


@pytest.mark.parametrize(
    ("code", "body", "kind"),
    [
        (401, {"status": "error", "reason": "Invalid API key."}, reoon.INVALID),  # seen live
        (200, {"status": "error", "reason": "Invalid API key."}, reoon.INVALID),
        (402, {"status": "error", "reason": "Payment required"}, reoon.OUT_OF_CREDITS),
        (400, {"status": "error", "reason": "Not enough credits."}, reoon.OUT_OF_CREDITS),
        (429, {"status": "error", "reason": "Slow down"}, reoon.BUSY),
        (500, {"status": "error", "reason": "Oops"}, reoon.UNAVAILABLE),
    ],
)
def test_errors(code: int, body: dict[str, str], kind: str) -> None:
    with respx.mock:
        respx.get(reoon.VERIFY_URL).respond(code, json=body)
        with pytest.raises(reoon.ReoonError) as caught:
            reoon.verify(KEY, EMAIL)
    assert caught.value.kind == kind


def test_a_timeout_or_a_page_that_isnt_json_is_unavailable() -> None:
    with respx.mock:
        respx.get(reoon.VERIFY_URL).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(reoon.ReoonError) as caught:
            reoon.verify(KEY, EMAIL)
        assert caught.value.kind == reoon.UNAVAILABLE
        respx.get(reoon.VERIFY_URL).respond(200, text="<html>busy</html>")
        with pytest.raises(reoon.ReoonError) as caught:
            reoon.verify(KEY, EMAIL)
        assert caught.value.kind == reoon.UNAVAILABLE


def test_the_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    with respx.mock:
        respx.get(reoon.VERIFY_URL).respond(401, json={"status": "error", "reason": "nope"})
        with pytest.raises(reoon.ReoonError):
            reoon.verify(KEY, EMAIL)
        respx.get(reoon.VERIFY_URL).respond(json=POWER)
        reoon.verify(KEY, EMAIL)
    assert KEY not in caplog.text and EMAIL not in caplog.text


def test_balance_uses_no_credit_and_reads_both_kinds() -> None:
    answer = {
        "api_status": "active",
        "remaining_daily_credits": 20,
        "remaining_instant_credits": 100,
        "status": "success",
    }
    with respx.mock:
        route = respx.get(reoon.BALANCE_URL).respond(json=answer)
        left = reoon.balance(KEY)
    assert parse_qs(urlsplit(str(route.calls.last.request.url)).query) == {"key": [KEY]}
    assert left == reoon.Balance(active=True, daily=20, instant=100) and left.left == 120
    with respx.mock:
        respx.get(reoon.BALANCE_URL).respond(json={"status": "success", "api_status": "paused"})
        assert reoon.balance(KEY) == reoon.Balance(active=False, daily=0, instant=0)


def test_nothing_is_sent_during_a_demo() -> None:
    token = outside.block()
    try:
        with respx.mock(assert_all_called=False) as mock:
            route = mock.get(reoon.VERIFY_URL).respond(json=POWER)
            with pytest.raises(outside.DemoBlocked):
                reoon.verify(KEY, EMAIL)
        assert not route.called
    finally:
        outside.unblock(token)


# --- What the user is told ---


@pytest.mark.parametrize(
    ("status", "catch_all", "says"),
    [
        ("safe", False, "mail server says asha.verma@northwind.example exists."),
        ("invalid", False, "doesn't exist. Don't send to it: it would bounce."),
        ("disabled", False, "doesn't exist."),
        ("catch_all", True, "accepts every address, so it can't tell"),
        ("unknown", True, "accepts every address, so it can't tell"),
        ("inbox_full", False, "its inbox is full"),
        ("spamtrap", False, "spam trap. Don't send to it."),
        ("role_account", False, "a shared inbox, not one person's."),
        ("unknown", False, "didn't say whether"),
    ],
)
def test_what_each_answer_tells_the_user(status: str, catch_all: bool, says: str) -> None:
    text = checks.said(reoon.Verdict(status, catch_all), EMAIL, "northwind.example")
    assert says in text


def contact(**kwargs: object) -> EmailContact:
    fields: dict[str, object] = {
        "email": EMAIL,
        "full_name": "Asha Verma",
        "source": EmailContact.Source.LIKELY,
    }
    return EmailContact(**{**fields, **kwargs})


def test_only_peoples_unchecked_addresses_get_a_check_button() -> None:
    assert cards.checkable(contact())
    assert cards.checkable(contact(source=EmailContact.Source.PUBLIC))
    assert not cards.checkable(contact(source=EmailContact.Source.INBOX))
    assert not cards.checkable(contact(checked="safe"))
    assert not cards.checkable(contact(verification=EmailContact.Verification.VALID))  # Hunter's


def test_a_checked_address_says_what_the_server_said_and_when() -> None:
    checked = contact(
        checked="invalid",
        checked_at=datetime(2026, 12, 8, 6, 0, tzinfo=UTC),
        verification=EmailContact.Verification.INVALID,
    )
    note = cards.checked_note(checked)
    assert note.endswith("(Checked 8 Dec.)") and "doesn't exist" in note
    assert cards.checked_note(contact()) == ""


def test_the_form_a_mail_server_accepted_is_the_pattern() -> None:
    from shortlist.emails import services

    mail = CompanyMail(domain="northwind.example", mx=True, server_form="flast")
    pattern = services.pattern_in(mail, [], [])
    assert pattern == finder.Pattern("flast", 0, 0, checked=True)
    assert pattern.address("Asha Verma", "northwind.example") == "averma@northwind.example"
    mail.server_form = checks.NONE  # none of the forms existed: back to public addresses
    assert services.pattern_in(mail, [], []) is None
    mail.mx = False
    mail.server_form = "flast"
    assert services.pattern_in(mail, [], []) is None


def test_the_forms_tried_for_one_name() -> None:
    tried = [finder.Pattern(f, 0, 0).address("Asha K. Verma", "x.example") for f in checks.FORMS]
    assert tried == ["asha.verma@x.example", "asha@x.example", "averma@x.example"]
