# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Career pages: the title, company and text each kind of page gives. The shapes were
seen on live posts on 2026-12-25 (jobs/page.py says which)."""

import json
from typing import Any

import pytest
import respx

from shortlist.jobs import ats, fetch, page, services
from shortlist.jobs.ats import AtsRef
from shortlist.jobs.models import DESCRIPTION_MAX

URL = "https://careers.example.com/jobs/1"
ABOUT = "We build payment APIs for Indian merchants and need someone who likes clear code. "
BODY = f"<p>{ABOUT * 5}</p><p>You know Python and SQL.</p>"
JOB: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Backend Engineer &amp; Mentor",
    "description": BODY,
    "hiringOrganization": {"@type": "Organization", "name": "Example Pvt Ltd"},
    "jobLocation": [
        {
            "@type": "Place",
            "address": {
                "addressLocality": "Pune",
                "addressRegion": "MH",
                "addressCountry": {"@type": "Country", "name": "IN"},
            },
        }
    ],
    "employmentType": ["FULL_TIME"],
}


def career_page(body: str, *published: Any, title: str = "", head: str = "") -> bytes:
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(p)}</script>' for p in published
    )
    return (
        f"<html><head><title>{title}</title>{head}{scripts}</head><body><main>{body}</main></body>"
        "</html>"
    ).encode()


def read(body: bytes, encoding: str | None = "utf-8") -> ats.JobPost:
    post = page.read(body, URL, encoding)
    assert post is not None
    return post


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: ["93.184.216.34"])


def test_a_page_that_starts_below_its_heading_keeps_the_jobs_name() -> None:
    post = read(career_page(BODY, title="Account Executive - Careers at Example"))
    assert post.text.startswith("Account Executive - Careers at Example\n")
    assert ABOUT.strip() in post.text
    assert post.title == ""  # the page's own words: the parser picks the title out of them


def test_the_longer_of_the_pages_two_names_is_kept() -> None:
    social = '<meta property="og:title" content="Auditor">'
    post = read(career_page(BODY, title="Job Application for Auditor at Example", head=social))
    assert post.text.startswith("Job Application for Auditor at Example\n")


def test_a_heading_the_text_and_the_name_leave_out_is_added() -> None:
    body = f"<nav><h1>Data Analyst</h1></nav>{BODY}"
    assert read(career_page(body, title="Careers")).text.startswith("Data Analyst · Careers\n")
    assert read(career_page(body)).text.startswith("Data Analyst\n")


def test_a_name_the_text_already_starts_with_isnt_repeated() -> None:
    body = f"<article><h2>Backend Engineer</h2>{BODY}</article>"
    assert read(career_page(body, title="Backend Engineer")).text.count("Backend Engineer") == 1


def test_published_job_data_names_the_job_and_its_place() -> None:
    post = read(career_page(BODY, JOB, title="Careers"))
    assert (post.title, post.location) == ("Backend Engineer & Mentor", "Pune, MH, IN")
    assert post.company == ""  # it can be a legal entity, so the parser decides
    header = "Backend Engineer & Mentor\nExample Pvt Ltd · Pune, MH, IN · Full time\n"
    assert post.text.startswith(header)


def test_a_remote_job_says_where_from() -> None:
    remote = {
        **JOB,
        "jobLocationType": "TELECOMMUTE",
        "applicantLocationRequirements": {"@type": "Country", "name": "India"},
    }
    assert "Remote (India)" in read(career_page(BODY, remote)).text


def test_the_pages_own_text_is_kept_because_the_published_one_leaves_parts_out() -> None:
    body = f"{BODY}<p>Basic qualifications: a degree in engineering.</p>"
    assert "Basic qualifications" in read(career_page(body, JOB)).text


def test_a_page_drawn_by_javascript_is_read_from_its_published_data() -> None:
    job = {
        **JOB,
        "qualifications": "<ul><li>2 years of Django</li></ul>",
        "experienceRequirements": {"monthsOfExperience": 24},
    }
    text = read(career_page("<div id=root></div>", {"@graph": [{"@type": "WebPage"}, job]})).text
    assert "You know Python and SQL." in text
    assert "Qualifications\n- 2 years of Django" in text and "Experience\n24 months" in text


def test_a_description_escaped_twice_is_still_text() -> None:
    escaped = BODY.replace("<", "&lt;").replace(">", "&gt;")
    text = read(career_page("", {**JOB, "description": escaped})).text
    assert "You know Python" in text and "<p>" not in text


def test_a_page_longer_than_we_keep_uses_the_published_text() -> None:
    more = "".join(f"<p>Question {i}: how does our bonus plan stay fair?</p>" for i in range(400))
    text = read(career_page(more + BODY, JOB)).text
    assert "You know Python and SQL." in text and len(text) < DESCRIPTION_MAX


def test_a_long_page_that_publishes_nothing_is_cut_to_what_we_keep() -> None:
    more = "".join(f"<p>Question {i}: how does our bonus plan stay fair?</p>" for i in range(400))
    assert len(read(career_page(BODY + more)).text) <= DESCRIPTION_MAX


def test_a_list_of_jobs_isnt_one_job() -> None:
    post = read(career_page(BODY, JOB, {**JOB, "title": "Designer"}, title="All jobs"))
    assert post.title == "" and post.text.startswith("All jobs\n")


@pytest.mark.parametrize(
    "published",
    [
        {"@type": "JobPosting"},
        {"@type": ["JobPosting"], "title": 5, "description": None, "jobLocation": "Pune"},
        ["text", None, 3],
        {"@graph": "JobPosting"},
    ],
)
def test_odd_published_data_is_ignored(published: Any) -> None:
    assert read(career_page(BODY, published, title="Tester")).text.startswith("Tester\n")


def test_broken_published_data_and_unknown_charsets_dont_stop_the_reading() -> None:
    broken = '<script type="application/ld+json">{"@type": "JobPosting", </script>'
    post = read(career_page(BODY, title="Tester", head=broken), "no-such-charset")
    assert post.text.startswith("Tester\n")


@pytest.mark.parametrize("body", [b"", b"<html></html>", career_page("<div id=root></div>")])
def test_a_page_with_no_job_text_is_none(body: bytes) -> None:
    assert page.read(body, URL) is None


# Greenhouse jobs shown on the company's own site.

BOARD = "https://boards-api.greenhouse.io/v1/boards"
GREENHOUSE = {
    "title": "Intern",
    "company_name": "Example Job Board",
    "location": {"name": "Pune"},
    "content": BODY,
}


@pytest.mark.parametrize(
    ("url", "board"),
    [
        ("https://stripe.com/jobs/search?gh_jid=8332467", "stripe"),
        ("https://careers.airbnb.com/positions/8332467?gh_jid=8332467", "airbnb"),
        ("https://www.example.co.in/jobs?gh_jid=8332467", "example"),
    ],
)
def test_a_company_sites_board_is_usually_named_like_it(url: str, board: str) -> None:
    assert ats.on_company_site(url) == [AtsRef("greenhouse", board, "8332467")]


@pytest.mark.parametrize("url", [URL, f"{URL}?gh_jid=", f"{URL}?gh_jid=12x", "https://x?gh_jid=1"])
def test_other_pages_have_no_board(url: str) -> None:
    assert ats.on_company_site(url) == []


@pytest.mark.parametrize(
    "code",
    [
        "https://boards.greenhouse.io/embed/job_board/js?for=examplehq",
        "https://boards.greenhouse.io/embed/job_app?token=1&amp;for=examplehq",
        "https://boards-api.greenhouse.io/v1/boards/examplehq/jobs",
        "https://job-boards.greenhouse.io/examplehq/jobs/77",
    ],
)
def test_the_pages_code_names_the_board(code: str) -> None:
    body = f'<script src="{code}"></script>'.encode()
    assert ats.on_company_site(f"{URL}?gh_jid=77", body) == [
        AtsRef("greenhouse", "examplehq", "77")
    ]


@respx.mock
def test_a_job_on_a_company_site_is_read_from_its_board() -> None:
    """The guess is wrong here, so the page is opened and its code tells."""
    respx.get(f"{BOARD}/example/jobs/77").respond(404, json={"status": 404})
    respx.get(f"{URL}?gh_jid=77").respond(
        html='<script src="https://boards.greenhouse.io/embed/job_board/js?for=examplehq"></script>'
    )
    respx.get(f"{BOARD}/examplehq/jobs/77").respond(json=GREENHOUSE)
    post = services.read_url(f"{URL}?gh_jid=77")
    assert (post.title, post.company, post.location) == ("Intern", "Example", "Pune")


@respx.mock
def test_a_company_site_without_a_known_board_is_read_as_a_page() -> None:
    respx.get(f"{BOARD}/example/jobs/77").respond(404, json={"status": 404})
    respx.get(f"{URL}?gh_jid=77").respond(
        content=career_page(BODY, title="Intern"), headers={"content-type": "text/html"}
    )
    assert services.read_url(f"{URL}?gh_jid=77").text.startswith("Intern\n")


# Workable.

WORKABLE = "https://apply.workable.com/api/v2/accounts/example/jobs/81B46579FE"


@respx.mock
def test_a_workable_job_is_read_through_the_data_its_page_reads() -> None:
    respx.get(WORKABLE).respond(
        json={
            "title": "Support Engineer",
            "locations": [
                {"city": "Pune", "region": "Maharashtra", "country": "India", "hidden": False},
                {"city": "Secret", "country": "India", "hidden": True},
            ],
            "workplace": "on_site",
            "type": "full",
            "description": BODY,
            "requirements": "<ul><li>SQL</li></ul>",
            "benefits": "",
        }
    )
    post = services.read_url("https://apply.workable.com/example/j/81B46579FE/")
    assert (post.title, post.location) == ("Support Engineer", "Pune, Maharashtra, India")
    assert post.text.startswith(
        "Support Engineer\nCareers page: example · Pune, Maharashtra, India · On site · Full-time\n"
    )
    assert post.text.endswith("Requirements\n- SQL")


@respx.mock
def test_a_workable_job_that_is_gone_says_so() -> None:
    respx.get(WORKABLE).respond(404)
    with pytest.raises(fetch.FetchError) as caught:
        services.read_url("https://apply.workable.com/example/j/81B46579FE/")
    assert caught.value.message == ats.GONE


# Short links.


@respx.mock
def test_a_short_link_to_a_job_board_is_read_from_the_board() -> None:
    respx.get("https://sho.rt/a").respond(
        302, headers={"location": "https://boards.greenhouse.io/example/jobs/77"}
    )
    respx.get("https://boards.greenhouse.io/example/jobs/77").respond(html="<p>shell</p>")
    respx.get(f"{BOARD}/example/jobs/77").respond(json=GREENHOUSE)
    assert services.read_url("https://sho.rt/a").title == "Intern"


def test_a_short_link_to_linkedin_asks_for_the_text_without_opening_it() -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://sho.rt/b").respond(
            302, headers={"location": "https://www.linkedin.com/jobs/view/1"}
        )
        linkedin = mock.get("https://www.linkedin.com/jobs/view/1").respond(html=BODY)
        with pytest.raises(fetch.FetchError) as caught:
            services.read_url("https://sho.rt/b")
        assert not linkedin.called
    assert "LinkedIn doesn't let other sites read" in caught.value.message


@respx.mock
def test_an_http_link_is_read_over_https() -> None:
    respx.get(URL).respond(
        content=career_page(BODY, title="Intern"), headers={"content-type": "text/html"}
    )
    assert services.read_url(URL.replace("https", "http")).url == URL
