# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Greenhouse / Lever / Ashby / ADP / Workday links and replies (spec 3.5, 9), on real
responses saved 2026-12-06 (ADP 2026-12-08, Workday 2026-12-09) and trimmed
(tests/fixtures/ats). Plus the job text helpers."""

import json
from pathlib import Path
from typing import Any

import pytest
import respx

from shortlist.jobs import ats, fetch, services
from shortlist.jobs.ats import AtsRef
from shortlist.jobs.text import clip, html_to_text, page_to_text, tidy

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "ats"
LEVER_ID = "6ed76ce8-4156-4b60-b120-403538bd66cd"
ASHBY_ID = "240d459b-696d-43eb-8497-fab3e56ecd9b"
ADP_CID = "f93572d0-23af-4fc8-978b-3dc51f63c8fa"
ADP_PAGE = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
WD = "https://agilonhealth.wd1.myworkdayjobs.com"
WD_POSTING = "India_Gurgaon/Associate-Software-Engineer_R003700-1"
WD_REF = AtsRef("workday", "agilonhealth", WD_POSTING, "wd1", "External")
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
            "https://apply.workable.com/acme-1/j/81b46579fe/apply/",
            AtsRef("workable", "acme-1", "81B46579FE"),
        ),
        ("https://apply.workable.com/acme-1/", None),
        ("https://apply.workable.com/j/81B46579FE", None),  # a short link: its redirect tells
        (
            f"https://jobs.lever.co/palantir/{LEVER_ID.upper()}/apply",
            AtsRef("lever", "palantir", LEVER_ID),
        ),
        (f"https://jobs.eu.lever.co/acme/{LEVER_ID}", AtsRef("lever", "acme", LEVER_ID, "eu")),
        (
            f"https://jobs.ashbyhq.com/openai/{ASHBY_ID}/application",
            AtsRef("ashby", "openai", ASHBY_ID),
        ),
        (  # a board's name can have spaces
            f"https://jobs.ashbyhq.com/The%20Browser%20Company/{ASHBY_ID}",
            AtsRef("ashby", "The Browser Company", ASHBY_ID),
        ),
        (f"https://jobs.ashbyhq.com/..%2F..%2Fx/{ASHBY_ID}", None),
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
        (f"{WD}/External/job/{WD_POSTING}", WD_REF),
        (f"{WD}/en-US/External/job/{WD_POSTING}?source=LinkedIn", WD_REF),
        (f"{WD}/External/job/{WD_POSTING}/apply/autofillWithResume", WD_REF),
        (
            f"{WD}/en-US/External/details/Associate-Software-Engineer_R003700-1",
            AtsRef(
                "workday",
                "agilonhealth",
                "Associate-Software-Engineer_R003700-1",
                "wd1",
                "External",
            ),
        ),
        (f"{WD}/External", None),  # the site's list of jobs: read as a page
        (f"{WD}/External/job/..%2F/x", None),
        (f"https://agilonhealth.wd1.myworkdayjobs.com.example.com/External/job/{WD_POSTING}", None),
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


def test_workday_api_url() -> None:
    assert ats.api_url(WD_REF) == f"{WD}/wday/cxs/agilonhealth/External/job/{WD_POSTING}"


def test_workday_job_becomes_plain_text() -> None:
    """The hiring entity's legal name goes in the header for the parser, not `company`."""
    post = ats.from_workday(load("workday_job.json"), "https://example.com/x")
    assert (post.title, post.company, post.location) == (
        "Associate Software Engineer",
        "",
        "India_Gurgaon",
    )
    assert post.url == f"{WD}/External/job/{WD_POSTING}"
    lines = post.text.splitlines()
    assert lines[0] == "Associate Software Engineer"
    assert lines[1] == (
        "MPHIN My Personal Health Record Express India Pvt. Ltd. (India) \u00b7 "
        "India_Gurgaon \u00b7 Full time \u00b7 Job ID: R003700 \u00b7 End Date: December 10, 2026"
    )
    assert "<" not in post.text and len(post.text) > 1000


@respx.mock
def test_reading_a_workday_job_through_its_api() -> None:
    api = ats.api_url(WD_REF)
    route = respx.get(api).respond(200, json=load("workday_job.json"))
    post = services.read_url(f"{WD}/en-US/External/job/{WD_POSTING}")
    assert post.title == "Associate Software Engineer"
    assert route.calls.last.request.headers["accept"] == "application/json"
    # Gone: Workday answers 404; an empty posting counts as gone too.
    respx.get(f"{WD}/wday/cxs/agilonhealth/External/job/Old_R1").respond(404, json={})
    respx.get(f"{WD}/wday/cxs/agilonhealth/External/job/Empty_R2").respond(200, json={})
    for name in ("Old_R1", "Empty_R2"):
        with pytest.raises(fetch.FetchError) as caught:
            services.read_url(f"{WD}/External/job/{name}")
        assert caught.value.message == ats.GONE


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


def test_an_ashby_boards_name_is_encoded_in_its_api_address() -> None:
    ref = AtsRef("ashby", "The Browser Company", ASHBY_ID)
    assert ats.api_url(ref).endswith("/job-board/The%20Browser%20Company")


def test_a_paragraph_inside_a_bullet_stays_on_the_bullets_line() -> None:
    html = "<ul><li><p>Python</p></li><li><p>SQL</p><ul><li><p>Joins</p></li></ul></li></ul>"
    assert html_to_text(html) == "- Python\n\n- SQL\n\n- Joins"
    assert html_to_text("<ul><li><ul><li>Only inner</li></ul></li><li></li></ul>") == "- Only inner"


def test_characters_the_database_refuses_become_spaces() -> None:
    assert html_to_text("<p>We build\x0bthings</p>") == "We build things"
    assert tidy("a\x00b\x07c\ud83dd") == "a b c d"
    data = {"title": "Back\x00end", "content": "<p>Python\x00 and\ud83d SQL</p>"}
    post = ats.from_greenhouse(data, "https://x.example")
    assert (post.title, post.text) == ("Back end", "Back end\n\nPython and SQL")


def test_table_cells_stay_apart() -> None:
    html = (
        "<table><tr><th>Experience</th><td>2 years</td></tr>"
        "<tr><th>Location</th><td><p>Pune</p></td></tr></table>"
    )
    assert html_to_text(html).split() == ["Experience", "2", "years", "Location", "Pune"]
    assert "Experience 2 years" in html_to_text(html)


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
