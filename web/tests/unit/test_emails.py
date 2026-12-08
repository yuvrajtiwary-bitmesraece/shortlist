"""Work emails without a key (spec 3.10, delta 2026-12-08), without a database: finding
addresses in pages (Cloudflare's hidden ones too), what each address is for, names and
the company's pattern, matching people to addresses, the company's domain, the lookup
itself (the company's site, GitHub, DNS and Exa mocked with respx), and the Gmail links
and which messages need writing."""

import json
import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.accounts.models import User
from shortlist.emails import cards, drafts, finder
from shortlist.emails.finder import Pattern, Seen
from shortlist.emails.models import EmailContact
from shortlist.jobs import fetch
from shortlist.jobs.models import Job
from shortlist.keys import guides
from shortlist.outreach import gmail, personal
from shortlist.outreach.models import OutreachDraft
from shortlist.referrers import exa, notes
from shortlist.referrers.models import ReferrerCandidate

DOMAIN = "northwind.example"
EXA = "https://api.exa.ai/search"


def hide(email: str, key: int = 0x2A) -> str:
    """Cloudflare's "email protection" encoding."""
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)


# --- Addresses in pages ---


def test_addresses_at_exactly_the_domain_each_once() -> None:
    text = (
        '<a href="mailto:Careers@Northwind.example">Careers@Northwind.example</a> '
        "meera.iyer@northwind.example, meera.iyer@northwind.example. "
        "someone@gmail.com x@mail.northwind.example y@northwind.example.org "
        "a..b@northwind.example"
    )
    assert finder.addresses(text, DOMAIN) == [
        "careers@northwind.example",
        "meera.iyer@northwind.example",
    ]


def test_addresses_cloudflare_hides_are_found() -> None:
    page = (
        f'<span class="__cf_email__" data-cfemail="{hide("hello@northwind.example")}">'
        "[email&#160;protected]</span>"
        f'<a href="/cdn-cgi/l/email-protection#{hide("jobs@northwind.example", 0x51)}">x</a>'
    )
    assert finder.addresses(page, DOMAIN) == ["hello@northwind.example", "jobs@northwind.example"]
    assert finder.cf_decode("zz") == "" and finder.cf_decode("2a") == ""


@pytest.mark.parametrize(
    ("email", "kind"),
    [
        ("careers@x.in", finder.HIRING),
        ("careers+india@x.in", finder.HIRING),
        ("talent-acquisition@x.in", finder.HIRING),
        ("recruitment@x.in", finder.HIRING),
        ("hr@x.in", finder.HIRING),
        ("hello@x.in", finder.GENERAL),
        ("founders@x.in", finder.GENERAL),
        ("support@x.in", finder.SKIP),
        ("security@x.in", finder.SKIP),
        ("no-reply@x.in", finder.SKIP),
        ("firstname.lastname@x.in", finder.SKIP),
        ("4f9a0c3d2e1b7a8c@x.in", finder.SKIP),
        ("meera.iyer@x.in", finder.PERSON),
        ("rohan@x.in", finder.PERSON),
    ],
)
def test_what_an_address_is_for(email: str, kind: str) -> None:
    assert finder.kind(email) == kind


# --- Names and the pattern ---


@pytest.mark.parametrize(
    ("name", "parts"),
    [
        ("Meera Iyer", ("meera", "iyer")),
        ("Dr. Zoë O'Brien", ("zoe", "obrien")),
        ("Asha K. Verma", ("asha", "verma")),
        ("Ajinkya G.", ("ajinkya", "g")),
        ("Prakash", ("prakash", "")),
        ("", ("", "")),
    ],
)
def test_name_parts(name: str, parts: tuple[str, str]) -> None:
    assert finder.name_parts(name) == parts


def test_which_formats_an_address_fits() -> None:
    assert finder.fits("meera.iyer", "meera", "iyer") == {"first.last"}
    assert finder.fits("miyer", "meera", "iyer") == {"flast"}
    assert finder.fits("meera", "meera", "iyer") == {"first"}
    assert finder.fits("meerai", "meera", "iyer") == {"firstl"}
    assert finder.fits("meera", "meera", "") == {"first"}
    assert finder.fits("rohan", "meera", "iyer") == set()


def test_the_pattern_needs_two_agreeing_and_most_of_them() -> None:
    two = [("Ananya Rao", "ananya.rao@x.in"), ("Vikram Shah", "vikram.shah@x.in")]
    assert finder.infer(two) == Pattern("first.last", 2, 2)
    assert finder.infer(two[:1]) is None  # one isn't a pattern
    split = [*two, ("Neha Gupta", "ngupta@x.in"), ("Karan Mehta", "kmehta@x.in")]
    assert finder.infer(split) is None  # 2 of 4: no telling which
    most = [*two, ("Priya Nair", "priya.nair@x.in"), ("Karan Mehta", "kmehta@x.in")]
    assert finder.infer(most) == Pattern("first.last", 3, 4)
    # One-word names (GitHub handles) say nothing.
    assert finder.infer([("ananyarao", "ananya.rao@x.in"), ("vik", "vik@x.in")]) is None


def test_a_pattern_makes_an_address_and_says_how() -> None:
    pattern = Pattern("first.last", 3, 4)
    assert pattern.address("Meera Iyer", DOMAIN) == "meera.iyer@northwind.example"
    assert pattern.address("Prakash", DOMAIN) == ""  # no last name, no guess
    assert pattern.describe(DOMAIN) == "firstname.lastname@northwind.example"
    assert Pattern("first", 2, 2).address("Prakash", DOMAIN) == "prakash@northwind.example"


def test_same_person() -> None:
    assert finder.same_person("Meera Iyer", "meera  iyer")
    assert finder.same_person("Meera I.", "Meera Iyer")
    assert not finder.same_person("Meera Iyer", "Meera Rao")
    assert not finder.same_person("Meera", "Meera Iyer")


# --- Matching people to addresses ---

SEEN = [
    Seen("ananya.rao@northwind.example", "Ananya Rao", "https://github.com/northwind-labs/api"),
    Seen("vikram.shah@northwind.example", "Vikram Shah", "https://github.com/northwind-labs/api"),
    Seen("priya.nair@northwind.example", "", "https://northwind.example/team"),
    Seen("careers@northwind.example", "", "https://northwind.example/careers"),
    Seen("rohan@northwind.example", "", "https://northwind.example/about"),
]


def test_a_named_address_is_theirs() -> None:
    found = finder.match("Ananya Rao", SEEN, None, DOMAIN)
    assert found == finder.Match(
        "ananya.rao@northwind.example", finder.PUBLIC, "https://github.com/northwind-labs/api"
    )


def test_an_unnamed_address_is_theirs_only_if_it_fits_their_whole_name() -> None:
    priya = finder.match("Priya Nair", SEEN, None, DOMAIN)
    assert priya and priya.email == "priya.nair@northwind.example" and priya.how == finder.PUBLIC
    # "rohan@" could be any Rohan, unless the company's addresses are firstname@.
    assert finder.match("Rohan Das", SEEN, None, DOMAIN) is None
    rohan = finder.match("Rohan Das", SEEN, Pattern("first", 2, 2), DOMAIN)
    assert rohan and rohan.email == "rohan@northwind.example" and rohan.how == finder.PUBLIC


def test_otherwise_the_pattern_gives_a_likely_address() -> None:
    pattern = finder.infer(finder.samples(SEEN, ["Priya Nair", "Meera Iyer"]))
    assert pattern == Pattern("first.last", 3, 3)
    meera = finder.match("Meera Iyer", SEEN, pattern, DOMAIN)
    assert meera == finder.Match("meera.iyer@northwind.example", finder.LIKELY)
    assert finder.match("Meera Iyer", SEEN, None, DOMAIN) is None


def test_two_people_with_the_same_name_get_no_published_address() -> None:
    seen = [Seen("asha.v@x.in", "Asha Verma"), Seen("asha.verma@x.in", "Asha Verma")]
    assert finder.match("Asha Verma", seen, None, "x.in") is None


# --- The company's domain ---


@pytest.mark.parametrize(
    ("host", "domain"),
    [
        ("careers.razorpay.com", "razorpay.com"),
        ("www.tcs.co.in", "tcs.co.in"),
        ("CodeRabbit.ai.", "coderabbit.ai"),
        ("localhost", ""),
        ("bad_host.com", ""),
        (None, ""),
    ],
)
def test_registrable(host: str | None, domain: str) -> None:
    assert finder.registrable(host) == domain


@pytest.mark.parametrize(
    ("domain", "company", "same"),
    [
        ("razorpay.com", "Razorpay Software Pvt Ltd", True),
        ("coderabbit.ai", "CodeRabbit AI", True),
        ("northwind.example", "Northwind Labs", True),
        ("northwind-labs.com", "Northwind Labs", True),
        ("acme.com", "Acme Robotics", False),  # too short to call a prefix the same
        ("contoso.com", "Northwind Labs", False),
    ],
)
def test_names_company(domain: str, company: str, same: bool) -> None:
    assert finder.names_company(domain, company) is same


def test_the_domain_from_the_job_post() -> None:
    company = "Northwind Labs"
    assert finder.domain_in_post("https://careers.northwind.example/jobs/1", "", company) == DOMAIN
    ats = "https://boards.greenhouse.io/northwind/jobs/1"
    assert finder.domain_in_post(ats, "Write to jobs@northwind.example", company) == DOMAIN
    assert finder.domain_in_post(ats, "See https://www.northwind.example/about", company) == DOMAIN
    # Not the company's: a job board, someone's Gmail, another company's site.
    assert finder.domain_in_post(ats, "Mail asha@gmail.com or see contoso.com", company) == ""


def test_the_domain_from_exa() -> None:
    results = [
        {"url": "https://www.linkedin.com/company/northwind", "title": "Northwind Labs"},
        {"url": "https://nwlabs.example/", "title": "Northwind Labs: build faster"},
    ]
    with respx.mock:
        route = respx.post(EXA).respond(json={"results": results, "costDollars": {"total": 0.007}})
        domain, cost = finder.domain_from_exa("exa-test-key", "Northwind Labs")
    assert (domain, cost) == ("nwlabs.example", 0.007)
    body = json.loads(route.calls.last.request.content)
    assert body["category"] == "company" and body["query"] == "Northwind Labs"


# --- The lookup ---


def _site(request: httpx.Request) -> httpx.Response:
    pages = {
        "/careers": (
            "<p>Write to careers@northwind.example. "
            '<a href="https://github.com/northwind-labs">GitHub</a> '
            '<a href="https://github.com/features">features</a></p>'
        ),
        "/team": "<p>Priya Nair, priya.nair@northwind.example</p>",
        "/contact": f'<a href="/cdn-cgi/l/email-protection#{hide(f"hello@{DOMAIN}")}">e</a>',
    }
    if request.url.path == "/.well-known/security.txt":
        return httpx.Response(
            200,
            text="Contact: mailto:security@northwind.example",
            headers={"content-type": "text/plain"},
        )
    if request.url.path in pages:
        return httpx.Response(200, html=pages[request.url.path])
    return httpx.Response(404)


def _commit(name: str, email: str) -> dict[str, Any]:
    who = {"name": name, "email": email, "date": "2026-11-30T10:00:00Z"}
    return {"commit": {"author": who, "committer": who}}


COMMITS = [
    _commit("Ananya Rao", "ananya.rao@northwind.example"),
    _commit("Vikram Shah", "Vikram.Shah@northwind.example"),
    _commit("Ananya Rao", "ananya.rao@northwind.example"),
    _commit("someone", "1234+someone@users.noreply.github.com"),
    _commit("Old Friend", "friend@gmail.com"),
]


def _github(mock: respx.MockRouter, *, org_blog: str = "https://northwind.example") -> respx.Route:
    api = {"host": "api.github.com"}
    mock.get(**api, path="/orgs/northwind-labs").respond(
        json={"login": "northwind-labs", "name": "Northwind Labs", "blog": org_blog}
    )
    mock.get(**api, path="/orgs/northwind-labs/repos").respond(
        json=[
            {"full_name": "northwind-labs/api", "fork": False, "archived": False},
            {"full_name": "northwind-labs/old", "fork": False, "archived": True},
            {"full_name": "northwind-labs/linux", "fork": True, "archived": False},
        ]
    )
    return mock.get(**api, path="/repos/northwind-labs/api/commits").respond(json=COMMITS)


def _mx(
    mock: respx.MockRouter, answer: list[dict[str, Any]] | None = None, status: int = 0
) -> None:
    body: dict[str, Any] = {"Status": status}
    if answer is not None:
        body["Answer"] = answer
    mock.get("https://dns.google/resolve").respond(json=body)


@pytest.fixture
def public_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])


@pytest.mark.usefixtures("public_ip")
def test_the_lookup_reads_the_site_github_and_dns() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).mock(side_effect=_site)
        commits = _github(mock)
        _mx(mock, [{"name": DOMAIN, "type": 15, "data": "1 mx.northwind.example."}])
        exa_calls = mock.post(EXA).respond(json={})
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="", github_token="gh-test")
    assert found.mx is True and found.org == "northwind-labs" and found.cost_usd == 0
    assert not exa_calls.called  # no key, no web search
    assert commits.calls.last.request.headers["Authorization"] == "Bearer gh-test"
    by_email = {s.email: s for s in found.seen}
    assert set(by_email) == {
        "ananya.rao@northwind.example",
        "vikram.shah@northwind.example",
        "careers@northwind.example",
        "priya.nair@northwind.example",
        "hello@northwind.example",
        "security@northwind.example",
    }
    assert by_email["vikram.shah@northwind.example"].name == "Vikram Shah"
    assert by_email["careers@northwind.example"].where == "https://northwind.example/careers"
    assert found.counts == {"site": 4, "github": 2, "web": 0}  # each address once
    # With those, a pattern, and a likely address for someone else.
    pattern = finder.infer(finder.samples(found.seen, ["Priya Nair"]))
    assert pattern == Pattern("first.last", 3, 3)


@pytest.mark.usefixtures("public_ip")
def test_an_org_that_isnt_the_companys_is_not_read() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).respond(404)
        search = mock.get(host="api.github.com", path="/search/users").respond(
            json={"items": [{"login": "northwind-labs"}]}
        )
        commits = _github(mock, org_blog="https://someone-else.example")
        _mx(mock, [])
        found = finder.discover(DOMAIN, "Acme Robotics", exa_key="", github_token="")
    assert search.called and "type:org" in str(search.calls.last.request.url.params["q"])
    assert not commits.called and found.org == "" and found.seen == []
    assert found.mx is False  # no MX record: the domain takes no email


@pytest.mark.usefixtures("public_ip")
def test_web_pages_that_mention_the_domain() -> None:
    results = [
        {"url": "https://blog.example/post", "text": "Mail neha.gupta@northwind.example or me."},
        {"url": "https://other.example/", "text": "nothing here"},
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).respond(404)
        mock.get(host="api.github.com").respond(404)
        _mx(mock, status=2)  # DNS trouble: we can't tell
        route = mock.post(EXA).respond(json={"results": results, "costDollars": {"total": 0.017}})
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="exa-test", github_token="")
    body = json.loads(route.calls.last.request.content)
    assert "category" not in body and body["contents"] == {"text": {"maxCharacters": 6000}}
    assert body["query"] == "Northwind Labs email address @northwind.example"
    assert found.seen == [Seen("neha.gupta@northwind.example", "", "https://blog.example/post")]
    assert found.cost_usd == 0.017 and found.mx is None and found.exa_error == ""


@pytest.mark.usefixtures("public_ip")
def test_exa_failing_still_gives_the_rest() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).mock(side_effect=_site)
        mock.get(host="api.github.com").respond(403)
        _mx(mock, [{"type": 15, "data": "1 mx."}])
        mock.post(EXA).respond(429)
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="exa-test", github_token="")
    assert found.exa_error == exa.BUSY and found.cost_usd == 0
    assert "careers@northwind.example" in {s.email for s in found.seen}


def test_no_key_guide_for_hunter_any_more() -> None:
    assert set(guides.GUIDES) == {"gemini", "pdl"}


def test_a_contact_never_prints_its_address() -> None:
    contact = EmailContact(email="meera.iyer@northwind.example", source="likely")
    assert "meera" not in str(contact)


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
