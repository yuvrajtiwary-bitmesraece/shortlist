"""Greenhouse / Lever / Ashby / ADP links and replies (spec 3.5, 9), on real responses
saved 2026-12-06 (ADP 2026-12-08) and trimmed (tests/fixtures/ats). Plus the job text
helpers."""

import json
from pathlib import Path
from typing import Any

import pytest
import respx

from shortlist.jobs import ats, fetch, services
from shortlist.jobs.ats import AtsRef
from shortlist.jobs.text import clip, html_to_text, page_to_text

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "ats"
LEVER_ID = "6ed76ce8-4156-4b60-b120-403538bd66cd"
ASHBY_ID = "240d459b-696d-43eb-8497-fab3e56ecd9b"
ADP_CID = "f93572d0-23af-4fc8-978b-3dc51f63c8fa"
ADP_PAGE = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
ADP_API = (
    "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/"
    "job-requisitions"
)


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text("utf-8"))


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])


@pytest.mark.parametrize(
    ("url", "ref"),
    [
        (
            "https://boards.greenhouse.io/stripe/jobs/8138044",
            AtsRef("greenhouse", "stripe", "8138044"),
        ),
        (
            "https://job-boards.greenhouse.io/stripe/jobs/8138044?gh_src=abc",
            AtsRef("greenhouse", "stripe", "8138044"),
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=stripe&token=8138044",
            AtsRef("greenhouse", "stripe", "8138044"),
        ),
        (f"https://jobs.lever.co/palantir/{LEVER_ID}", AtsRef("lever", "palantir", LEVER_ID)),
        (
            f"https://jobs.lever.co/palantir/{LEVER_ID.upper()}/apply",
            AtsRef("lever", "palantir", LEVER_ID),
        ),
        (f"https://jobs.eu.lever.co/acme/{LEVER_ID}", AtsRef("lever", "acme", LEVER_ID, "eu")),
        (
            f"https://jobs.ashbyhq.com/openai/{ASHBY_ID}/application",
            AtsRef("ashby", "openai", ASHBY_ID),
        ),
        (
            f"{ADP_PAGE}?cid={ADP_CID}&ccId=19000101_000003&jobId=594166&source=LR&lang=en_US",
            AtsRef("adp", ADP_CID, "594166", "en_US"),
        ),
        (
            f"{ADP_PAGE}?cid={ADP_CID.upper()}&jobId=594166&lang=fr_CA",
            AtsRef("adp", ADP_CID, "594166", "fr_CA"),
        ),
        (
            f"{ADP_PAGE}?cid={ADP_CID}&jobId=594166&lang=x",
            AtsRef("adp", ADP_CID, "594166", "en_US"),
        ),
        (f"{ADP_PAGE}?cid=nope&jobId=594166", None),
        (f"{ADP_PAGE}?cid={ADP_CID}&jobId=12a", None),
        (f"{ADP_PAGE}?cid={ADP_CID}", None),
        (  # answered 500 for the same job: read as a page
            f"https://workforcenow.cloud.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
            f"?cid={ADP_CID}&jobId=594166",
            None,
        ),
        ("https://job-boards.eu.greenhouse.io/acme/jobs/123", None),  # no EU API: read as a page
        ("https://boards.greenhouse.io/stripe/jobs/not-a-number", None),
        ("https://jobs.lever.co/palantir", None),
        ("https://jobs.ashbyhq.com/openai/not-a-uuid", None),
        ("https://stripe.com/jobs/search?gh_jid=8138044", None),
    ],
)
def test_ats_links_are_recognised(url: str, ref: AtsRef | None) -> None:
    assert ats.parse_ats_url(url) == ref


def test_api_urls() -> None:
    assert ats.api_url(AtsRef("greenhouse", "stripe", "1")) == (
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs/1"
    )
    assert ats.api_url(AtsRef("lever", "acme", LEVER_ID, "eu")) == (
        f"https://api.eu.lever.co/v0/postings/acme/{LEVER_ID}"
    )
    assert ats.api_url(AtsRef("ashby", "openai", ASHBY_ID)) == (
        "https://api.ashbyhq.com/posting-api/job-board/openai"
    )
    assert ats.api_url(AtsRef("adp", ADP_CID, "594166", "fr_CA")) == (
        f"{ADP_API}/594166?cid={ADP_CID}&lang=fr_CA"
    )


def test_greenhouse_job_becomes_plain_text() -> None:
    post = ats.from_greenhouse(
        load("greenhouse_job.json"), "https://boards.greenhouse.io/stripe/jobs/8138044"
    )
    assert (post.title, post.company, post.location) == (
        "Account Executive, AI Sales",
        "Stripe",
        "San Francisco, CA",
    )
    lines = post.text.splitlines()
    assert lines[:2] == ["Account Executive, AI Sales", "Stripe · San Francisco, CA"]
    assert "<" not in post.text and "&lt;" not in post.text and "&amp;" not in post.text
    assert post.url == "https://stripe.com/jobs/search?gh_jid=8138044"


def test_lever_job_keeps_its_lists() -> None:
    post = ats.from_lever(load("lever_job.json"), "https://jobs.lever.co/palantir/x")
    assert post.title == "Administrative Business Partner" and post.company == ""
    assert post.text.splitlines()[1] == "Singapore, Singapore · Hybrid · Full-time"
    assert "What We Require" in post.text
    assert "\n- At least three years" in post.text
    assert "\xa0" not in post.text


def test_ashby_board_reply_is_searched_for_the_job() -> None:
    post = ats.from_ashby(load("ashby_board.json"), ASHBY_ID, "https://jobs.ashbyhq.com/openai/x")
    board = {j["id"]: j for j in load("ashby_board.json")["jobs"]}
    assert post.title == board[ASHBY_ID]["title"]
    assert post.url == board[ASHBY_ID]["jobUrl"]
    with pytest.raises(fetch.FetchError) as caught:
        ats.from_ashby(load("ashby_board.json"), "00000000-0000-0000-0000-000000000000", "u")
    assert caught.value.message == ats.GONE


def test_adp_job_becomes_plain_text() -> None:
    post = ats.from_adp(load("adp_job.json"), "https://workforcenow.adp.com/x")
    assert (post.title, post.company, post.location, post.url) == (
        "Software Engineer",
        "",
        "Noida, Uttar Pradesh, IN",
        "https://workforcenow.adp.com/x",
    )
    lines = post.text.splitlines()
    assert lines[:2] == ["Software Engineer", "Noida, Uttar Pradesh, IN"]
    assert "About Rightsline:" in post.text
    assert "\u2019" in post.text  # &rsquo; became a real apostrophe
    assert "<" not in post.text and "&rsquo;" not in post.text and "font-family" not in post.text


@respx.mock
def test_reading_an_adp_job_that_is_gone_says_so() -> None:
    # A job that's gone: 200 with an empty requisition. An unknown company: 404 (HTML).
    respx.get(f"{ADP_API}/1?cid={ADP_CID}&lang=en_US").respond(
        200, json={"postingInstructions": [], "links": [], "requisitionLocations": []}
    )
    respx.get(f"{ADP_API}/2?cid={ADP_CID}&lang=en_US").respond(404, text="<html>404</html>")
    for job_id in ("1", "2"):
        with pytest.raises(fetch.FetchError) as caught:
            ats.read(AtsRef("adp", ADP_CID, job_id, "en_US"), "https://workforcenow.adp.com/x")
        assert caught.value.message == ats.GONE


@respx.mock
def test_reading_a_removed_greenhouse_job_says_so() -> None:
    respx.get("https://boards-api.greenhouse.io/v1/boards/stripe/jobs/1").respond(
        404, json=load("greenhouse_not_found.json")
    )
    with pytest.raises(fetch.FetchError) as caught:
        ats.read(AtsRef("greenhouse", "stripe", "1"), "https://boards.greenhouse.io/stripe/jobs/1")
    assert caught.value.message == ats.GONE


@respx.mock
def test_reading_a_lever_job_through_its_api() -> None:
    route = respx.get(f"https://api.lever.co/v0/postings/palantir/{LEVER_ID}").respond(
        200, json=load("lever_job.json")
    )
    post = ats.read(
        AtsRef("lever", "palantir", LEVER_ID), f"https://jobs.lever.co/palantir/{LEVER_ID}"
    )
    assert post.title == "Administrative Business Partner"
    assert route.calls.last.request.headers["accept"] == "application/json"


@respx.mock
def test_a_reply_that_isnt_json_is_unreadable() -> None:
    respx.get("https://api.ashbyhq.com/posting-api/job-board/openai").respond(200, text="<html>")
    with pytest.raises(fetch.FetchError) as caught:
        ats.read(AtsRef("ashby", "openai", ASHBY_ID), "https://jobs.ashbyhq.com/openai/x")
    assert caught.value.message == ats.UNREADABLE


def test_html_fragments_keep_paragraphs_and_bullets() -> None:
    html = (
        "<h3>About</h3><p>Hi&nbsp;there</p><ul><li>One</li><li><b>Two</b> words</li></ul>"
        "End<br>Last<script>x()</script>"
    )
    assert html_to_text(html) == "About\n\nHi there\n\n- One\n\n- Two words\n\nEnd\nLast"


def test_whole_pages_lose_their_navigation() -> None:
    body = "We build payment APIs for Indian merchants and need a backend engineer. " * 6
    page = (
        "<html><body><nav>Home Careers Login</nav><article><h1>Backend Engineer</h1>"
        f"<p>{body}</p><ul><li>3 years of Python</li></ul></article>"
        "<footer>© Example Ltd</footer></body></html>"
    )
    text = page_to_text(page.encode(), "https://jobs.example.com/1")
    assert "We build payment APIs" in text and "Login" not in text


def test_clip_cuts_at_a_line_break() -> None:
    text = "a" * 60 + "\n" + "b" * 60
    assert clip(text, 100) == "a" * 60
    assert clip("short", 100) == "short"


@pytest.mark.parametrize(
    ("url", "site"),
    [
        ("https://www.linkedin.com/jobs/view/123", "LinkedIn"),
        ("https://in.linkedin.com/jobs/view/123", "LinkedIn"),
        ("https://lnkd.in/abc", "LinkedIn"),
        ("https://www.naukri.com/job-listings-x", "Naukri"),
        ("https://notlinkedin.com/jobs/1", None),
    ],
)
def test_linkedin_and_naukri_are_paste_only(url: str, site: str | None) -> None:
    assert services.paste_only_site(url) == site


def test_reading_a_linkedin_link_asks_for_the_text_without_fetching() -> None:
    with respx.mock(assert_all_called=False) as mock:
        with pytest.raises(fetch.FetchError) as caught:
            services.read_url("https://www.linkedin.com/jobs/view/123")
        assert not mock.calls
    assert "LinkedIn doesn't let other sites read its job posts" in caught.value.message


@respx.mock
def test_a_page_that_isnt_html_is_refused() -> None:
    respx.get("https://jobs.example.com/jd.pdf").respond(
        200, content=b"%PDF-1.7", headers={"content-type": "application/pdf"}
    )
    with pytest.raises(fetch.FetchError) as caught:
        services.read_url("https://jobs.example.com/jd.pdf")
    assert "Paste it instead" in caught.value.message


@respx.mock
def test_a_page_with_little_text_is_refused() -> None:
    respx.get("https://jobs.example.com/spa").respond(
        200, html="<html><body><div id=root></div></body></html>"
    )
    with pytest.raises(fetch.FetchError) as caught:
        services.read_url("https://jobs.example.com/spa")
    assert "couldn't find the job text" in caught.value.message
