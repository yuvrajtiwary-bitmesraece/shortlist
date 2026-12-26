# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Work emails without a key (spec 3.10, delta 2026-12-08), without a database: finding
addresses in pages (Cloudflare's hidden ones too) and the name written next to each, what
each address is for, names and the company's pattern, matching people to addresses, the
company's domain, which of its pages to read, the lookup itself (the company's site, its
robots.txt and sitemap, DNS and Exa mocked with respx; never GitHub or LinkedIn), the
search for one person, and the Gmail links and which messages need writing."""

import json
import time
import uuid
from collections import Counter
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
        # How companies in India write them, and hiring as one word of several
        ("hrd@x.in", finder.HIRING),
        ("hrteam@x.in", finder.HIRING),
        ("hr.india@x.in", finder.HIRING),
        ("campus.hiring@x.in", finder.HIRING),
        ("india-careers@x.in", finder.HIRING),
        ("resumes@x.in", finder.HIRING),
        ("cv@x.in", finder.HIRING),
        ("apply@x.in", finder.HIRING),
        # Names that start like them
        ("hritik@x.in", finder.PERSON),
        ("hrishikesh.rao@x.in", finder.PERSON),
        ("job.varghese@x.in", finder.PERSON),
        ("cv.raman@x.in", finder.PERSON),
        # "international" isn't "intern", and these in a job post aren't for applying
        ("international@x.in", finder.PERSON),
        ("internal@x.in", finder.PERSON),
        ("accommodations@x.in", finder.SKIP),
        ("recruiting-accommodations@x.in", finder.SKIP),
        ("careers-privacy@x.in", finder.SKIP),
        ("recruitment.fraud@x.in", finder.SKIP),
        ("jobs-noreply@x.in", finder.SKIP),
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
        # What people add after their name isn't their surname.
        ("Asha Verma, PhD", ("asha", "verma")),
        ("Asha Verma, M.Tech, PMP", ("asha", "verma")),
        ("Asha Verma Ph.D.", ("asha", "verma")),
        ("Ashok K. Gupta MBA", ("ashok", "gupta")),
        ("John Smith Jr.", ("john", "smith")),
        ("John Smith III", ("john", "smith")),
        ("Priya Sharma (She/Her)", ("priya", "sharma")),
        ("Amit Jain | Hiring SDEs", ("amit", "jain")),
        ("Amit Jain - Google", ("amit", "jain")),
        ("Adv. Rohan Mehta", ("rohan", "mehta")),
        ("Anne-Marie O'Neil", ("anne", "oneil")),
        # Letters that have no accent to drop.
        ("\u0141ukasz Nowak", ("lukasz", "nowak")),
        ("S\u00f8ren Wei\u00df", ("soren", "weiss")),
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
    # One-word names (handles) say nothing.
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
    Seen("ananya.rao@northwind.example", "Ananya Rao", "https://blog.example/launch"),
    Seen("vikram.shah@northwind.example", "Vikram Shah", "https://blog.example/launch"),
    Seen("priya.nair@northwind.example", "", "https://northwind.example/team"),
    Seen("careers@northwind.example", "", "https://northwind.example/careers"),
    Seen("rohan@northwind.example", "", "https://northwind.example/about"),
]


def test_a_named_address_is_theirs() -> None:
    found = finder.match("Ananya Rao", SEEN, None, DOMAIN)
    assert found == finder.Match(
        "ananya.rao@northwind.example", finder.PUBLIC, "https://blog.example/launch"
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
        "/careers": "<p>Write to careers@northwind.example.</p>",
        "/team": (
            "<p>Priya Nair, priya.nair@northwind.example. "
            "Karan Mehta, karan.mehta@northwind.example</p>"
        ),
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
def test_the_lookup_reads_the_site_and_dns_and_never_github() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).mock(side_effect=_site)
        github = mock.route(host__regex=r"(^|\.)github(usercontent)?\.(com|io)$").respond(200)
        _mx(mock, [{"name": DOMAIN, "type": 15, "data": "1 mx.northwind.example."}])
        exa_calls = mock.post(EXA).respond(json={})
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="")
    assert found.mx is True and found.cost_usd == 0
    assert not exa_calls.called  # no key, no web search
    assert not github.called  # GitHub's policies forbid its data for cold email
    by_email = {s.email: s for s in found.seen}
    assert set(by_email) == {
        "careers@northwind.example",
        "priya.nair@northwind.example",
        "karan.mehta@northwind.example",
        "hello@northwind.example",
        "security@northwind.example",
    }
    assert by_email["careers@northwind.example"].where == "https://northwind.example/careers"
    assert by_email["priya.nair@northwind.example"].name == "Priya Nair"  # written beside it
    assert by_email["careers@northwind.example"].name == ""
    assert found.counts == {"site": 5, "web": 0}
    # With those, a pattern, and a likely address for someone else.
    pattern = finder.infer(finder.samples(found.seen, ["Priya Nair", "Karan Mehta"]))
    assert pattern == Pattern("first.last", 2, 2)


@pytest.mark.usefixtures("public_ip")
def test_a_domain_with_no_mx_record() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).respond(404)
        _mx(mock, [])
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="")
    assert found.mx is False and found.seen == []  # the domain takes no email


@pytest.mark.usefixtures("public_ip")
def test_web_pages_that_mention_the_domain_but_not_githubs_or_linkedins() -> None:
    results = [
        {"url": "https://blog.example/post", "text": "Mail neha.gupta@northwind.example or me."},
        {"url": "https://talks.example/2026", "text": "Speaker: Dev Patel <dev@northwind.example>"},
        {
            "url": "https://github.com/northwind/api/blob/main/AUTHORS",
            "text": "a.b@northwind.example",
        },
        {"url": "https://raw.githubusercontent.com/x/y/z", "text": "c.d@northwind.example"},
        {"url": "https://northwind.github.io/team", "text": "e.f@northwind.example"},
        {"url": "https://in.linkedin.com/in/someone", "text": "g.h@northwind.example"},
        {"url": "https://other.example/", "text": "nothing here"},
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).respond(404)
        _mx(mock, status=2)  # DNS trouble: we can't tell
        route = mock.post(EXA).respond(json={"results": results, "costDollars": {"total": 0.034}})
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="exa-test")
    body = json.loads(route.calls.last.request.content)
    assert "category" not in body and body["contents"] == {"text": {"maxCharacters": 10000}}
    assert body["query"] == '"@northwind.example" Northwind Labs email'
    assert body["type"] == "lite" and body["numResults"] == 20
    assert body["excludeDomains"] == [
        "github.com",
        "githubusercontent.com",
        "github.io",
        "linkedin.com",
    ]
    assert found.seen == [
        Seen("neha.gupta@northwind.example", "", "https://blog.example/post"),
        Seen("dev@northwind.example", "Dev Patel", "https://talks.example/2026"),
    ]
    assert found.cost_usd == 0.034 and found.mx is None and found.exa_error == ""


@pytest.mark.usefixtures("public_ip")
def test_exa_failing_still_gives_the_rest() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(host=DOMAIN).mock(side_effect=_site)
        _mx(mock, [{"type": 15, "data": "1 mx."}])
        mock.post(EXA).respond(429)
        found = finder.discover(DOMAIN, "Northwind Labs", exa_key="exa-test")
    assert found.exa_error == exa.BUSY and found.cost_usd == 0
    assert "careers@northwind.example" in {s.email for s in found.seen}


# --- Whose address it is ---


@pytest.mark.parametrize(
    ("page", "email", "name"),
    [
        ("<p>Priya Nair, priya@northwind.example</p>", "priya@northwind.example", "Priya Nair"),
        (
            '<a href="mailto:karan.mehta@northwind.example?subject=Hi">Karan Mehta</a>',
            "karan.mehta@northwind.example",
            "Karan Mehta",
        ),
        (
            "<li>Asha K. Verma: <a href="
            f'"/cdn-cgi/l/email-protection#{hide("asha.verma@northwind.example")}">'
            "[email&#160;protected]</a></li>",
            "asha.verma@northwind.example",
            "Asha K. Verma",
        ),
        ("Dev Patel &lt;dpatel@northwind.example&gt;", "dpatel@northwind.example", "Dev Patel"),
        # Fitting the whole name beats being nearer and fitting only the first name.
        (
            "Ravi Shah leads design. Ravi Kumar: ravi.shah@northwind.example",
            "ravi.shah@northwind.example",
            "Ravi Shah",
        ),
        ("Ravi Kumar: ravi@northwind.example", "ravi@northwind.example", "Ravi Kumar"),
        # Names that don't fit the address, and words that aren't names, aren't its owner.
        ("Rahul Verma (sales). Write to priya@northwind.example", "priya@northwind.example", ""),
        ("Contact Priya: priya@northwind.example", "priya@northwind.example", ""),
        # Inboxes have no owner.
        ("Priya Nair, careers@northwind.example", "careers@northwind.example", ""),
    ],
)
def test_the_name_written_beside_an_address(page: str, email: str, name: str) -> None:
    by_email = {s.email: s.name for s in finder.found_in(page, DOMAIN, "https://x.example/")}
    assert by_email[email] == name


def test_page_text_keeps_the_addresses_tags_hide() -> None:
    page = (
        "<head><title>T</title></head><script>var a='x@northwind.example'</script>"
        '<p>Hi <a href="mailto:asha@northwind.example">Asha</a> &amp; <b>team</b></p>'
    )
    assert finder.plain(page) == "Hi asha@northwind.example Asha & team"


# --- Which of the company's pages to read ---


@pytest.mark.parametrize(
    ("url", "points"),
    [
        (f"https://{DOMAIN}/team", 10),
        (f"https://www.{DOMAIN}/en/team/", 10),
        (f"https://{DOMAIN}/fr/team", 0),  # another language: the same people again
        (f"https://{DOMAIN}/about/leadership", 7),
        (f"https://{DOMAIN}/our-people", 10),
        (f"https://blog.{DOMAIN}/authors/asha", 3),
        (f"https://{DOMAIN}/newsroom/series-c", 4),
        (f"https://{DOMAIN}/blog", 2),
        (f"https://{DOMAIN}/blog/launch-week", 0),
        # A post whose title has "people" or "team" in it isn't a team page.
        (f"https://{DOMAIN}/blog/burning-out-the-people-who-keep-it-alive", 0),
        (f"https://{DOMAIN}/case-studies/a-tool-their-team-can-trust", 0),
        (f"https://{DOMAIN}/agentic-change-management", 0),
        (f"https://{DOMAIN}/press-kit.pdf", 0),
        (f"https://{DOMAIN}/products", 0),
        (f"https://{DOMAIN}/", 0),
        (f"https://{DOMAIN}/a/b/c/team", 0),  # too deep
        ("https://other.example/team", 0),
        (f"mailto:team@{DOMAIN}", 0),
    ],
)
def test_how_likely_a_page_names_people(url: str, points: int) -> None:
    assert finder.score(url, DOMAIN) == points


def test_the_best_pages_to_read() -> None:
    urls = [
        f"https://{DOMAIN}/blog/launch-week",
        f"https://{DOMAIN}/press",
        f"https://www.{DOMAIN}/team/",
        f"https://{DOMAIN}/team",  # the same page
        f"https://{DOMAIN}/contact",
        "https://other.example/team",
    ]
    skip = {f"{DOMAIN}/contact"}  # read anyway
    assert finder.pick(urls, DOMAIN, skip, 2) == [
        f"https://www.{DOMAIN}/team/",
        f"https://{DOMAIN}/press",
    ]


ROBOTS = f"User-agent: *\nDisallow: /private\nSitemap: https://{DOMAIN}/sitemap_index.xml\n"
INDEX = (
    '<?xml version="1.0"?><sitemapindex>'
    f"<sitemap><loc>https://{DOMAIN}/post-sitemap.xml</loc></sitemap>"
    f"<sitemap><loc>https://{DOMAIN}/page-sitemap.xml</loc></sitemap></sitemapindex>"
)
PAGES_MAP = (
    '<?xml version="1.0"?><urlset>'
    f"<url><loc>https://{DOMAIN}/leadership</loc></url>"
    f"<url><loc>https://{DOMAIN}/private/team</loc></url>"
    f"<url><loc>https://{DOMAIN}/pricing</loc></url></urlset>"
)


def _crawled_site(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/robots.txt":
        return httpx.Response(200, text=ROBOTS, headers={"content-type": "text/plain"})
    xml = {"/sitemap_index.xml": INDEX, "/page-sitemap.xml": PAGES_MAP, "/post-sitemap.xml": ""}
    if path in xml:
        return httpx.Response(200, text=xml[path], headers={"content-type": "application/xml"})
    pages = {
        "/": '<a href="/press">Press</a> <a href="https://elsewhere.example/team">Partner</a>',
        "/leadership": "<h2>Meera Iyer</h2><p>CEO · meera.iyer@northwind.example</p>",
        "/press": "<p>Media: Arjun Rao, arjun.rao@northwind.example</p>",
        "/private/team": "<p>secret.person@northwind.example</p>",
    }
    if path in pages:
        return httpx.Response(200, html=pages[path])
    return httpx.Response(404)


@pytest.mark.usefixtures("public_ip")
def test_the_site_its_sitemap_and_home_page_lead_to_as_robots_txt_allows() -> None:
    with respx.mock(assert_all_called=False) as mock:
        site = mock.get(host=DOMAIN).mock(side_effect=_crawled_site)
        elsewhere = mock.get(host="elsewhere.example").respond(200)
        seen = finder.site(DOMAIN)
    read = {call.request.url.path for call in site.calls}
    assert {"/leadership", "/press", "/page-sitemap.xml"} <= read
    assert "/private/team" not in read  # robots.txt says no
    assert "/pricing" not in read  # names nobody
    assert not elsewhere.called  # another site
    assert {(s.email, s.name, s.where) for s in seen} == {
        ("meera.iyer@northwind.example", "Meera Iyer", f"https://{DOMAIN}/leadership"),
        ("arjun.rao@northwind.example", "Arjun Rao", f"https://{DOMAIN}/press"),
    }


def test_a_team_page_listed_after_a_shops_products_is_found() -> None:
    """Only the first 50,000 of a sitemap's pages were looked at, all of them scored (2 s
    of CPU): a team page listed after them was never read."""
    products = "".join(
        f"<url><loc>https://{DOMAIN}/products/item-{n}-blue-widget</loc></url>"
        for n in range(60_000)
    )
    team = f"<url><loc>https://{DOMAIN}/about/our-team</loc></url>"
    pages = finder._sitemap_pages(f"<urlset>{products}{team}</urlset>", [], DOMAIN)
    assert pages == [f"https://{DOMAIN}/about/our-team"]  # the products never reach scoring


def test_no_page_is_fetched_once_the_crawls_time_is_up() -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(host=DOMAIN).respond(200, html=f"<p>asha@{DOMAIN}</p>")
        url = f"https://{DOMAIN}/team"
        assert finder._page(url, deadline=time.monotonic() + finder.MIN_FETCH_S / 2) == (url, "")
    assert not route.called


@pytest.mark.usefixtures("public_ip")
def test_a_site_whose_robots_txt_says_no_isnt_read() -> None:
    def no(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, html=f"<p>Asha Rao, asha.rao@{DOMAIN}</p>")

    with respx.mock(assert_all_called=False) as mock:
        site = mock.get(host=DOMAIN).mock(side_effect=no)
        assert finder.site(DOMAIN) == []
    assert {call.request.url.path for call in site.calls} == {"/robots.txt", "/sitemap.xml", "/"}


# --- One person ---


def test_the_search_for_one_person() -> None:
    results = [
        {
            "url": "https://conf.example/speakers",
            "text": "Meera Iyer (meera.iyer@northwind.example)",
        },
        {"url": "https://www.linkedin.com/in/meera", "text": "meera@northwind.example"},
        {"url": "https://news.example/x", "text": "Press: press@northwind.example, no names"},
    ]
    with respx.mock:
        route = respx.post(EXA).respond(json={"results": results, "costDollars": {"total": 0.012}})
        seen, cost = finder.person("exa-test", 'Meera "M" Iyer', DOMAIN)
    body = json.loads(route.calls.last.request.content)
    assert body["query"] == '"Meera M Iyer" "@northwind.example"'
    assert body["type"] == "lite" and body["numResults"] == 8 and "category" not in body
    assert body["excludeDomains"] == [
        "github.com",
        "githubusercontent.com",
        "github.io",
        "linkedin.com",
    ]
    assert seen == [
        Seen("meera.iyer@northwind.example", "Meera Iyer", "https://conf.example/speakers"),
        Seen("press@northwind.example", "", "https://news.example/x"),
    ]
    assert cost == 0.012


def test_no_key_guide_for_hunter_any_more() -> None:
    assert set(guides.GUIDES) == {"gemini", "exa"}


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


def test_no_email_is_written_to_an_address_that_bounced() -> None:
    person = _person()
    found = {person.id: {"connection_note": _note("b1")}}
    bounced = EmailContact(id=uuid.uuid4(), outcome=EmailContact.Outcome.BOUNCED)
    assert notes.todo([person], found, "b1", {person.id: bounced}, {}) == []


def test_hr_emails_to_write() -> None:
    written, old, missing = (EmailContact(id=uuid.uuid4()) for _ in range(3))
    emails = {written.id: _draft(written.id, "b1"), old.id: _draft(old.id, "b0")}
    assert drafts.todo([written, old, missing], emails, "b1") == [old, missing]


# --- Who runs the mail, and guessing (delta 2026-12-08) ---


@pytest.mark.parametrize(
    ("hosts", "provider"),
    [
        (["aspmx.l.google.com.", "alt1.aspmx.l.google.com."], finder.GOOGLE),
        (["smtp.google.com"], finder.GOOGLE),
        (["northwind-example.mail.protection.outlook.com."], finder.MICROSOFT),
        (["mx.zoho.in.", "mx2.zoho.in."], finder.ZOHO),
        (["mx.northwind.example."], ""),
        (["aspmx.l.google.com.", "mx.zoho.in."], ""),  # a mix: can't say
        (["notgoogle.com."], ""),
        ([], ""),
    ],
)
def test_who_runs_the_mail(hosts: list[str], provider: str) -> None:
    assert finder.provider_of(hosts) == provider


def test_the_mail_server_check_says_who_runs_it() -> None:
    with respx.mock(assert_all_called=False) as mock:
        _mx(
            mock,
            [
                {"name": DOMAIN, "type": 15, "data": "1 aspmx.l.google.com."},
                {"name": DOMAIN, "type": 15, "data": "5 alt1.aspmx.l.google.com."},
            ],
        )
        assert finder.mail_server(DOMAIN) == (True, finder.GOOGLE)
    with respx.mock(assert_all_called=False) as mock:
        _mx(mock, [{"name": DOMAIN, "type": 15, "data": ""}])
        assert finder.mail_server(DOMAIN) == (True, "")
    with respx.mock(assert_all_called=False) as mock:
        _mx(mock, None, status=3)  # no such domain
        assert finder.mail_server(DOMAIN) == (False, "")
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://dns.google/resolve").respond(500, text="busy")
        assert finder.mail_server(DOMAIN) == (None, "")


def test_guesses_start_with_what_works_at_more_companies() -> None:
    assert finder.guess_order() == list(finder.GUESS_ORDER)
    learned = Counter({"first.last": 3, "flast": 1})
    assert finder.guess_order(learned)[:3] == ["first.last", "flast", "first"]


def test_the_next_guess_skips_what_was_tried_and_puts_bounces_last() -> None:
    order = list(finder.GUESS_ORDER)
    assert finder.next_guess("Meera Iyer", DOMAIN, order) == ("first", f"meera@{DOMAIN}")
    tried = finder.next_guess("Meera Iyer", DOMAIN, order, tried={"first"})
    assert tried == ("first.last", f"meera.iyer@{DOMAIN}")
    # firstname.lastname@ bounced for someone else here: tried after the others.
    later = finder.next_guess(
        "Meera Iyer", DOMAIN, order, tried={"first"}, bounced_here={"first.last"}
    )
    assert later == ("flast", f"miyer@{DOMAIN}")
    # A one-word name only fits firstname@; once tried, there's nothing left.
    assert finder.next_guess("Meera", DOMAIN, order) == ("first", f"meera@{DOMAIN}")
    assert finder.next_guess("Meera", DOMAIN, order, tried={"first"}) is None
    # "S Karthik" is Karthik, with an initial.
    assert finder.next_guess("S Karthik", DOMAIN, order) == ("first", f"karthik@{DOMAIN}")
    assert finder.guess_parts("Meera Iyer") == ("meera", "iyer")
    assert finder.guess_parts("S K") == ("s", "k")


@pytest.mark.parametrize(
    ("domain", "company", "theirs"),
    [
        ("hcltech.com", "HCL Technologies", True),
        ("techmahindra.com", "Tech Mahindra", True),
        ("mahindra.com", "Tech Mahindra", False),
        ("mahindra.com", "Mahindra Finance", False),
        ("tatatechnologies.com", "Tata Technologies", True),
        ("razorpay.com", "Razorpay Software Pvt Ltd", True),
    ],
)
def test_a_site_named_like_the_company_or_like_its_group(
    domain: str, company: str, theirs: bool
) -> None:
    assert finder.names_company(domain, company) is theirs


@pytest.mark.parametrize(
    "written",
    [
        r'{"html":"\u003cb\u003ecareers@acme.com\u003c/b\u003e"}',
        r'"Write to us at\ncareers@acme.com"',
        r"'\x3Ecareers@acme.com'",
        '<a href="mailto:%20careers@acme.com">Mail us</a>',
        '<a href="mailto:careers%40acme.com">Mail us</a>',
        "&#99;areers&#64;acme.com",
        "careers&commat;acme.com",
    ],
)
def test_an_address_written_in_codes_is_read_as_people_see_it(written: str) -> None:
    """Gupshup's page gave "u003edpo@" as an address, 2026-12-25."""
    assert finder.addresses(written, "acme.com") == ["careers@acme.com"]


@pytest.mark.parametrize("unit", ["<a ", "<", "<b data-x "])
def test_a_page_of_broken_tags_is_read_quickly(unit: str) -> None:
    page = unit * (300_000 // len(unit)) + '<a class="x" href="mailto:asha@example.com">Mail</a>'
    started = time.process_time()
    assert "asha@example.com" in finder.plain(page)
    assert time.process_time() - started < 5
