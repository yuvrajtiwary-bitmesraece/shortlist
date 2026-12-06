"""Emails with Hunter (spec 3.10) without a database: the client (key in a header,
costs, Hunter's own error codes, outside data cleaned), names, the key guide, the
Gmail links, and which messages need writing. Hunter is mocked with respx."""

import json
import logging
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.accounts.models import User
from shortlist.emails import cards, drafts, hunter, services
from shortlist.emails.models import EmailContact
from shortlist.jobs.models import Job
from shortlist.keys import guides, validators
from shortlist.outreach import gmail, personal
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers import notes
from shortlist.referrers.models import ReferrerCandidate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "hunter"
STATIC = Path(__file__).resolve().parents[2] / "static"
API = "https://api.hunter.io/v2"
KEY = "hunter-test-key-not-real-9876wxyz"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hunter, "RETRY_WAIT_S", 0)


# --- The account (free) and the key ---


def test_the_key_goes_in_a_header_never_the_url() -> None:
    with respx.mock:
        route = respx.get(f"{API}/account").respond(json=fixture("account.json"))
        assert hunter.credits_left(KEY) == 47
    request = route.calls.last.request
    assert request.headers["X-API-KEY"] == KEY and KEY not in str(request.url)


@pytest.mark.parametrize(
    ("requests", "left"),
    [
        (fixture("account.json")["data"]["requests"], 47),
        (fixture("account_split.json")["data"]["requests"], 17),  # no shared pool
        ({"credits": {"used": 0.5, "available": 50.0, "remaining": 49.5}}, 49),  # half credits
        ({"credits": {"used": 12, "available": 50}}, 38),  # no "remaining"
        ({"credits": {"used": 60, "available": 50, "remaining": -10}}, 0),
        ({"credits": {"remaining": "lots"}}, None),
        ({"verifications": {"remaining": 9}}, None),
        ({}, None),
    ],
)
def test_credits_left_from_the_account(requests: dict[str, Any], left: int | None) -> None:
    assert hunter.credits_from({"data": {"requests": requests}}) == left


def test_a_working_key_passes_the_free_test() -> None:
    with respx.mock:
        respx.get(f"{API}/account").respond(json=fixture("account.json"))
        result = validators.check("hunter", KEY)
    assert result.ok and result.credits_left == 47


def test_a_refused_key_says_where_to_copy_it_again() -> None:
    with respx.mock:
        respx.get(f"{API}/account").respond(401, json=fixture("error_401.json"))
        result = validators.check("hunter", KEY)
    assert not result.ok and result.message == validators.HUNTER_REFUSED


# --- Hunter's errors: 403 is its rate limit, 429 its monthly limit ---


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, "error_401.json", hunter.INVALID),
        (429, "error_429.json", hunter.OUT_OF_CREDITS),
        (451, "error_451.json", hunter.CLAIMED),
        (400, "error_400.json", hunter.REJECTED),
        (422, "error_400.json", hunter.REJECTED),
        (500, None, hunter.UNAVAILABLE),
    ],
)
def test_errors_become_plain_messages(status: int, body: str | None, kind: str) -> None:
    with respx.mock:
        respx.get(f"{API}/email-finder").respond(status, json=fixture(body) if body else None)
        with pytest.raises(hunter.HunterError) as caught:
            hunter.find_email(KEY, first_name="Meera", last_name="Iyer", domain="n.example")
    assert caught.value.kind == kind and caught.value.message == hunter.MESSAGES[kind]


def test_the_rate_limit_is_retried_once() -> None:
    with respx.mock:
        route = respx.get(f"{API}/account")
        route.side_effect = [
            httpx.Response(403, json=fixture("error_403.json")),
            httpx.Response(200, json=fixture("account.json")),
        ]
        assert hunter.credits_left(KEY) == 47
    assert route.call_count == 2


def test_the_rate_limit_twice_says_try_again() -> None:
    with respx.mock:
        route = respx.get(f"{API}/account").respond(403, json=fixture("error_403.json"))
        with pytest.raises(hunter.HunterError) as caught:
            hunter.credits_left(KEY)
    assert caught.value.kind == hunter.BUSY and route.call_count == 2


def test_no_answer_is_unavailable() -> None:
    with respx.mock:
        respx.get(f"{API}/account").mock(side_effect=httpx.ConnectTimeout("slow"))
        with pytest.raises(hunter.HunterError) as caught:
            hunter.credits_left(KEY)
    assert caught.value.kind == hunter.UNAVAILABLE


def test_logs_never_carry_the_key_or_the_person(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with respx.mock:
        respx.get(f"{API}/email-finder").respond(400, json=fixture("error_400.json"))
        with pytest.raises(hunter.HunterError):
            hunter.find_email(KEY, first_name="Meera", last_name="Iyer", domain="n.example")
    assert "wrong_params" in caplog.text
    assert KEY not in caplog.text and "Meera" not in caplog.text and "Iyer" not in caplog.text


# --- Email Finder ---


def test_find_email_by_name_and_domain() -> None:
    with respx.mock:
        route = respx.get(f"{API}/email-finder").respond(json=fixture("email_finder.json"))
        found = hunter.find_email(
            KEY, first_name="Meera", last_name="Iyer", domain="northwind.example"
        )
    params = route.calls.last.request.url.params
    assert dict(params) == {
        "first_name": "Meera",
        "last_name": "Iyer",
        "domain": "northwind.example",
    }
    assert found == hunter.Email(
        address="meera.iyer@northwind.example",
        first_name="Meera",
        last_name="Iyer",
        position="Engineering Manager",
        confidence=91,
        verification="valid",
    )


def test_without_a_domain_hunter_gets_the_company_name() -> None:
    with respx.mock:
        route = respx.get(f"{API}/email-finder").respond(json=fixture("email_finder.json"))
        hunter.find_email(KEY, first_name="Meera", last_name="Iyer", company="Northwind Labs")
    params = route.calls.last.request.url.params
    assert params["company"] == "Northwind Labs" and "domain" not in params
    with pytest.raises(ValueError, match="domain or a company"):
        hunter.find_email(KEY, first_name="Meera", last_name="Iyer")


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json=fixture("email_finder_none.json")),
        httpx.Response(404, json={"errors": [{"id": "not_found", "code": 404}]}),
        httpx.Response(200, json={"data": {**fixture("email_finder.json")["data"], "email": "x"}}),
        httpx.Response(
            200,
            json={"data": {**fixture("email_finder.json")["data"], "email": "javascript:alert(1)"}},
        ),
    ],
)
def test_nothing_found_or_nothing_usable_is_none(reply: httpx.Response) -> None:
    with respx.mock:
        respx.get(f"{API}/email-finder").mock(return_value=reply)
        assert (
            hunter.find_email(KEY, first_name="Rohan", last_name="Das", domain="n.example") is None
        )


@pytest.mark.parametrize(
    ("value", "address"),
    [
        ("Meera.Iyer@Northwind.example ", "meera.iyer@northwind.example"),
        ("meera@northwind.example?cc=evil@example.com", ""),
        ("meera@northwind.example\nBcc: evil@example.com", ""),
        ("a" * 250 + "@n.example", ""),
        (None, ""),
    ],
)
def test_only_real_looking_addresses_are_kept(value: object, address: str) -> None:
    assert hunter.clean_address(value) == address


# --- Domain Search (HR) ---


def test_hr_emails_ask_for_named_hr_people_only() -> None:
    with respx.mock:
        route = respx.get(f"{API}/domain-search").respond(json=fixture("domain_search.json"))
        found = hunter.hr_emails(KEY, domain="northwind.example", limit=3)
    params = dict(route.calls.last.request.url.params)
    assert params == {
        "department": "hr",
        "type": "personal",
        "limit": "3",
        "domain": "northwind.example",
    }
    assert [(e.address, e.full_name, e.confidence, e.verification) for e in found] == [
        ("karan.shah@northwind.example", "Karan Shah", 84, "risky"),
        ("priya.nair@northwind.example", "Priya Nair", 96, "valid"),
        ("neha.gupta@northwind.example", "Neha Gupta", 72, "unknown"),
    ]


def test_hr_emails_never_return_more_than_asked() -> None:
    with respx.mock:
        respx.get(f"{API}/domain-search").respond(json=fixture("domain_search.json"))
        assert len(hunter.hr_emails(KEY, company="Northwind Labs", limit=2)) == 2
    for limit in (0, hunter.FREE_PLAN_RESULTS + 1):
        with pytest.raises(ValueError):
            hunter.hr_emails(KEY, domain="n.example", limit=limit)


# --- Email Verifier ---


@pytest.mark.parametrize(
    ("status", "ours"),
    [
        ("valid", "valid"),
        ("invalid", "invalid"),
        ("accept_all", "risky"),
        ("webmail", "risky"),
        ("disposable", "risky"),
        ("unknown", "unknown"),
        ("something new", "unknown"),
    ],
)
def test_verification_statuses(status: str, ours: str) -> None:
    body = {"data": {**fixture("email_verifier.json")["data"], "status": status}}
    with respx.mock:
        route = respx.get(f"{API}/email-verifier").respond(json=body)
        assert hunter.verify(KEY, "neha.gupta@northwind.example") == ours
    assert route.calls.last.request.url.params["email"] == "neha.gupta@northwind.example"


@pytest.mark.parametrize("status", [202, 222])
def test_an_unfinished_check_is_unknown(status: int) -> None:
    with respx.mock:
        respx.get(f"{API}/email-verifier").respond(status, json={"data": {}})
        assert hunter.verify(KEY, "neha.gupta@northwind.example") == "unknown"


# --- Names ---


@pytest.mark.parametrize(
    ("full_name", "parts"),
    [
        ("Meera Iyer", ("Meera", "Iyer")),
        ("Meera K. Iyer", ("Meera", "Iyer")),
        ("Anne-Marie D'Souza", ("Anne-Marie", "D'Souza")),
        ("Cher", ("", "")),
        ("Name not shown", ("", "")),
        ("R2D2 Smith", ("", "")),
        ("", ("", "")),
    ],
)
def test_the_finder_needs_a_first_and_last_name(full_name: str, parts: tuple[str, str]) -> None:
    assert services.split_name(full_name) == parts


def test_a_contact_never_prints_its_address() -> None:
    contact = EmailContact(email="meera.iyer@northwind.example", source="hunter_finder")
    assert "meera" not in str(contact)


# --- The key screen's guide ---


def test_the_hunter_guide_has_the_specs_four_steps_and_notes() -> None:
    guide = guides.GUIDES["hunter"]
    assert guide.site_url == "https://hunter.io/users/sign_up"
    assert guide.key_page_url == "https://hunter.io/api-keys"
    for shot in guide.shots:
        image = STATIC / shot.path
        assert image.is_file(), shot.path
        assert "PLACEHOLDER" in image.read_text(encoding="utf-8")  # until Yuvraj records them
    text = " ".join(guide.notes)
    for point in ("Free", "50 credits", "card", "What goes where", "delete the key"):
        assert point in text
    # The cost of each action, before any is spent.
    assert "1 credit, and only if Hunter finds one" in text and "up to 3" in text
    assert "half a credit" in text and len(guide.faq) >= 3


# --- Gmail links to a found address ---


def test_the_gmail_link_is_addressed_to_them() -> None:
    url, cut = gmail.fit_gmail("meera.iyer@northwind.example", "Backend Engineer", "Hi Meera,")
    query = parse_qs(urlsplit(url).query)
    assert not cut and query["to"] == ["meera.iyer@northwind.example"]
    assert "to=meera.iyer%40northwind.example" in url
    mailto = gmail.mailto_url("meera.iyer@northwind.example", "Subject", "Body")
    assert mailto.startswith("mailto:meera.iyer%40northwind.example?subject=Subject")


def _draft(contact_id: uuid.UUID, basis: str = "b1") -> OutreachDraft:
    return personal.email_row(
        User(),
        Job(id=uuid.uuid4()),
        contact_id,
        {
            "subject": "Backend Engineer application — Asha Verma",
            "body": "Hi Meera,\n\nI've applied.",
            "word_count": 4,
            "max_words": 120,
            "shortened": [],
            "why_me": True,
        },
        basis,
        candidate_id=None,
    )


def test_an_email_box_has_the_draft_and_its_links() -> None:
    contact = EmailContact(
        id=uuid.uuid4(), email="meera.iyer@northwind.example", full_name="Meera Iyer"
    )
    draft = _draft(contact.id)
    box = cards.box(contact, draft)
    assert box.first_name == "Meera" and box.draft is draft and not box.gmail_cut
    assert "to=meera.iyer%40northwind.example" in box.gmail_url
    assert box.mailto_url.startswith("mailto:meera.iyer%40northwind.example")
    empty = cards.box(contact, None)
    assert empty.gmail_url == "" and empty.mailto_url == ""


def test_an_email_draft_remembers_its_address_and_basis() -> None:
    contact_id = uuid.uuid4()
    draft = _draft(contact_id)
    assert draft.kind == "cold_email" and draft.run_id is None
    assert draft.meta["email_contact_id"] == str(contact_id) and draft.meta["basis"] == "b1"
    assert draft.char_count == len(draft.body) and draft.meta["why_me"]
    assert personal.email_is_current(draft, "b1")
    assert not personal.email_is_current(draft, "b2") and not personal.email_is_current(None, "b1")


# --- Which messages need writing ---


def _person(status: str = "shown") -> ReferrerCandidate:
    return ReferrerCandidate(id=uuid.uuid4(), full_name="Meera Iyer", status=status)


def _note(basis: str) -> OutreachDraft:
    return OutreachDraft(kind="connection_note", body="Hi", meta={"basis": basis})


def test_a_found_address_adds_the_email_to_the_persons_messages() -> None:
    fresh, stale_note, with_email, email_ok = (_person() for _ in range(4))
    left = _person("left")
    found = {
        stale_note.id: {"connection_note": _note("old")},
        with_email.id: {"connection_note": _note("b1")},
        email_ok.id: {"connection_note": _note("b1")},
    }
    contact, contact_ok = (EmailContact(id=uuid.uuid4()) for _ in range(2))
    contacts = {with_email.id: contact, email_ok.id: contact_ok, left.id: EmailContact()}
    emails = {contact_ok.id: _draft(contact_ok.id, "b1")}
    todos = notes.todo(
        [fresh, stale_note, with_email, email_ok, left], found, "b1", contacts, emails
    )
    assert [(t.person, t.kinds) for t in todos] == [
        (fresh, ("connection_note", "referral_request")),
        (stale_note, ("connection_note", "referral_request")),
        (with_email, ("cold_email",)),
    ]
    assert todos[2].contact is contact
    # Block 6's view of it is unchanged: notes only.
    assert notes.stale([fresh, with_email], found, "b1") == [fresh]


def test_hr_emails_to_write() -> None:
    written, old, missing = (EmailContact(id=uuid.uuid4()) for _ in range(3))
    emails = {written.id: _draft(written.id, "b1"), old.id: _draft(old.id, "b0")}
    assert drafts.todo([written, old, missing], emails, "b1") == [old, missing]
