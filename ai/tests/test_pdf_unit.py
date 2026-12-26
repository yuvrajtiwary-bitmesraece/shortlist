# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The one-page resume PDF (spec 3.7), compiled for real with the XCharter fonts."""

import io
from typing import Any

import pytest
from pypdf import PdfReader

from shortlist_ai.graphs.application import draft
from shortlist_ai.pdf import renderer
from shortlist_ai.resumes.content import items

from .resume_data import bullet, content, header, material

LONG = (
    "Built and shipped the payments ledger reconciliation service in Django with "
    "PostgreSQL, handling retries, idempotency keys and nightly audits for merchants"
)


def _text(pdf: bytes) -> str:
    return " ".join(" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(pdf)).pages)


def _many_jobs(jobs: int) -> dict[str, Any]:
    """`jobs` jobs of 4 long bullets each; later jobs' later bullets rank lowest."""
    doc = content()
    item = doc["sections"][0]["items"][0]
    doc["sections"][0]["items"] = [
        dict(
            item,
            org=f"Org {i}",
            bullets=[dict(bullet(f"b{i}{k}", LONG, "e1"), rank=4 * i + k) for k in range(4)],
        )
        for i in range(jobs)
    ]
    return doc


def test_a_resume_renders_to_one_page_with_real_contact_details() -> None:
    rendered = renderer.render(draft.original_content(material()), header(), "+91 90000 00000")
    assert rendered.pdf.startswith(b"%PDF-")
    assert (rendered.pages, rendered.dropped, rendered.rerenders, rendered.density) == (1, 0, 0, 0)
    text = _text(rendered.pdf)
    for expected in (
        "Asha Verma",
        "asha@example.com",
        "+91 90000 00000",
        "Pune",
        "github.com/example-asha",
        "Backend Engineering Intern",
        "Acme Payments",
        "Built REST APIs in Django for the payments ledger serving 2,000 merchants",
        "Published the tool at github.com/example-asha/ledger; 120 stars",  # short, linked
        "Example Institute of Technology",
        "Won first place at a 24-hour campus hackathon",
    ):
        assert expected in text, expected
    assert "[URL_1]" not in text and "https://" not in text
    assert "not a url" not in text  # only http(s) links go in the header


def test_user_text_is_never_read_as_typst_markup() -> None:
    tricky = 'Built #strong[x] with *stars*, _under_, $x$, @ref, <tag> and "quotes" \\ ok'
    doc = content(experience=[bullet("b1", tricky, "e1")])
    text = _text(renderer.render(doc, header(), "").pdf)
    assert '#strong[x] with *stars*, _under_, $x$, @ref, <tag> and "quotes" \\ ok' in text


def test_an_overlong_resume_tightens_its_layout_before_dropping_anything() -> None:
    rendered = renderer.render(_many_jobs(6), header(), "")  # 24 long bullets
    assert (rendered.pages, rendered.density, rendered.dropped) == (1, renderer.MAX_DENSITY, 0)


def test_then_it_drops_the_lowest_ranked_lines_to_fit() -> None:
    doc = _many_jobs(8)  # 32 long bullets
    rendered = renderer.render(doc, header(), "")
    assert (rendered.pages, rendered.dropped) == (1, 8)
    kept = [len(i["bullets"]) for i in items(rendered.content, "experience")]
    assert kept == [4, 4, 4, 4, 4, 2, 1, 1]  # highest rank first, never an entry's last
    assert len(items(doc, "experience")[0]["bullets"]) == 4  # input not mutated


def test_a_resume_that_can_never_be_one_page_keeps_every_line() -> None:
    # It lost 16 lines and ran to two pages all the same (2026-12-26).
    doc = _many_jobs(10)
    rendered = renderer.render(doc, header(), "")
    assert (rendered.pages, rendered.dropped, rendered.density) == (2, 0, 0)
    assert rendered.content == doc
    assert _text(rendered.pdf).count("Built and shipped the payments ledger") == 40


def test_a_longer_one_takes_the_roomiest_layout_with_the_fewest_pages() -> None:
    doc = _many_jobs(17)
    rendered = renderer.render(doc, header(), "")
    pages = [
        renderer.page_count(renderer.compile_pdf(renderer.document(doc, header(), "", d)))
        for d in range(renderer.MAX_DENSITY + 1)
    ]
    assert rendered.pages == min(pages) < max(pages)
    assert rendered.density == pages.index(min(pages)) and rendered.dropped == 0


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (("Asha Verma", "Zeta (India) Pvt. Ltd.", "SDE-1 / Backend"),
         "Asha_Verma_Zeta_India_Pvt_Ltd_SDE_1_Backend.pdf"),
        (("Zoë Ångström", "Café", ""), "Zoe_Angstrom_Cafe.pdf"),
        (("\u0141ukasz S\u00f8rensen", "", ""), "Lukasz_Sorensen.pdf"),
        (("", "", ""), "Resume.pdf"),
        (("..", "../etc", "/passwd"), "etc_passwd.pdf"),
        (("A" * 200, "B", "C"), "A" * 116 + ".pdf"),
    ],
)  # fmt: skip
def test_file_names_are_short_and_plain(parts: tuple[str, str, str], expected: str) -> None:
    name = renderer.file_name(*parts)
    assert name == expected and len(name) <= renderer.MAX_FILE_NAME


def test_a_project_shows_every_link() -> None:
    doc = content()
    project = items(doc, "projects")[0]
    project["links"] = ["https://github.com/example-asha/ledger", "https://ledger.example.com"]
    shown = renderer.document(doc, header(), "")["projects"][0]["links"]
    assert shown == [
        {"url": "https://github.com/example-asha/ledger", "label": "GitHub"},
        {"url": "https://ledger.example.com", "label": "Live"},
    ]
    text = _text(renderer.render(doc, header(), "").pdf)
    assert "Ledger CLI | GitHub | Live" in text  # its tech is in the bullet already


def _read(runs: list[dict[str, Any]]) -> tuple[str, list[tuple[str, str]]]:
    """What a line reads as, and each link's text and address."""
    return "".join(r["t"] for r in runs), [(r["t"], r["url"]) for r in runs if r["url"]]


def test_a_skills_line_shows_each_profile_as_its_site_in_link_blue() -> None:
    cc, lc = "https://www.codechef.com/users/asha", "https://leetcode.com/u/asha/"
    text, links = _read(renderer.rich(f"{cc}, {lc}", labels=True))
    assert text == "CodeChef, LeetCode"
    assert links == [("CodeChef", cc), ("LeetCode", lc)]
    # A word that already names the site gets the link, wherever it sits in its clause.
    text, links = _read(renderer.rich(f"CodeChef 4★ (max 1854) ({cc}), Codeforces", labels=True))
    assert text == "CodeChef 4★ (max 1854), Codeforces"
    assert links == [("CodeChef", cc)]


def test_pull_requests_papers_and_unknown_sites_read_cleanly() -> None:
    pr1 = "https://github.com/example/toolkit/pull/851"
    pr2 = "https://github.com/example/toolkit/pull/756"
    text, _ = _read(renderer.rich(f"Merged pull requests {pr1} {pr2}", labels=True))
    assert text == "Merged pull requests #851 #756"
    text, links = _read(renderer.rich(f"Merged PR 851 {pr1} into the toolkit"))
    assert text == "Merged PR 851 into the toolkit" and links == [("851", pr1)]
    text, _ = _read(
        renderer.rich("Research: https://doi.org/10.1145/3600 https://asha.dev", labels=True)
    )
    assert text == "Research: Paper asha.dev"
    # In a sentence a site's name reads well; a common noun ("at Paper") doesn't.
    text, _ = _read(renderer.rich("Ranked top 2% on https://leetcode.com/u/asha"))
    assert text == "Ranked top 2% on LeetCode"
    text, _ = _read(renderer.rich("Published at https://doi.org/10.1145/3600"))
    assert text == "Published at doi.org/10.1145/3600"


def test_the_pdf_prints_no_raw_address_in_skills() -> None:
    doc = content()
    doc["skill_lines"] = [
        "Languages: Python, Go",
        "Competitive Programming: CodeChef (3 star) https://www.codechef.com/users/asha, "
        "https://leetcode.com/u/asha",
    ]
    data = renderer.document(doc, header(), "")
    assert [s["label"] for s in data["skills"]] == ["Languages", "Competitive Programming"]
    text = _text(renderer.render(doc, header(), "").pdf)
    assert "Competitive Programming: CodeChef (3 star), LeetCode" in text
    assert "https://" not in text and "codechef.com" not in text


def test_a_pull_request_after_a_word_naming_it_reads_as_its_number() -> None:
    pr = "https://github.com/example/toolkit/pull/"
    text, _ = _read(renderer.rich(f"Open source: PRs {pr}851 {pr}756", labels=True))
    assert text == "Open source: PRs #851 #756"
    text, _ = _read(renderer.rich(f"Open source: {pr}851, {pr}756", labels=True))
    assert text == "Open source: PR #851, PR #756"


def test_no_symbol_prints_as_an_empty_box() -> None:
    # Every character of the symbol blocks people paste into a resume. A missing glyph
    # reads back from the PDF as U+0000.
    symbols = [chr(c) for c in range(0x2600, 0x27C0)]
    doc = content()
    texts = ["Rows " + " ".join(symbols[i : i + 40]) for i in range(0, len(symbols), 40)]
    doc["sections"][0]["items"][0]["bullets"] = [
        bullet(f"b{i}", text, "e1") for i, text in enumerate(texts)
    ]
    pdf = renderer.compile_pdf(renderer.document(doc, header(), ""))
    assert "\x00" not in "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


@pytest.mark.parametrize(
    ("written", "printed"),
    [
        ("\u2705 Shipped it \u2728", "Shipped it"),
        ("3\u2715 faster, 2\u2716 cheaper", "3\u00d7 faster, 2\u00d7 cheaper"),
        ("Handled 10^6 rows in O(n^2)", "Handled 10\u2076 rows in O(n\u00b2)"),
        ("Errors under 10^-3", "Errors under 10\u207b\u00b3"),
        ("Saved \u20b92,00,000 \u2192 \u2265 40%", "Saved \u20b92,00,000 \u2192 \u2265 40%"),
        ("Wrote ^1.2 ranges and a^b", "Wrote ^1.2 ranges and a^b"),
    ],
)
def test_symbols_on_the_page(written: str, printed: str) -> None:
    doc = content()
    doc["sections"][0]["items"][0]["bullets"] = [bullet("b1", written, "e1")]
    data = renderer.document(doc, header(), "")
    assert "".join(r["t"] for r in data["experience"][0]["bullets"][0]) == printed
    assert printed in _text(renderer.compile_pdf(data))


@pytest.mark.parametrize(
    ("line", "printed"),
    [
        ("LeetCode: https://leetcode.com/u/a (Knight, 1900)", "LeetCode (Knight, 1900)"),
        ("LeetCode: https://leetcode.com/u/a", "LeetCode"),
        ("CodeChef: https://codechef.com/users/a 3 star", "CodeChef: 3 star"),
        ("Codeforces - https://codeforces.com/profile/a, 1650", "Codeforces, 1650"),
        ("Codeforces - https://codeforces.com/profile/a - 1650", "Codeforces - 1650"),
        ("GitHub | https://github.com/a", "GitHub"),
        ("GitHub: https://github.com/a LeetCode: https://leetcode.com/u/a", "GitHub, LeetCode"),
        ("Rated 5 \u2605 on CodeChef https://codechef.com/users/a", "Rated 5 \u2605 on CodeChef"),
    ],
)
def test_nothing_is_left_dangling_where_an_address_was(line: str, printed: str) -> None:
    for labels in (False, True):
        assert "".join(run["t"] for run in renderer.rich(line, labels=labels)) == printed


def test_a_link_keeps_its_address_whatever_is_in_it() -> None:
    links = header()
    links.url_map["[URL_1]"] = "https://github.com/example-asha/a^2"
    doc = content()
    doc["sections"][0]["items"][0]["bullets"] = [bullet("b1", "Built the ledger [URL_1]", "e1")]
    (runs,) = renderer.document(doc, links, "")["experience"][0]["bullets"]
    assert [r["url"] for r in runs if r["url"]] == ["https://github.com/example-asha/a^2"]
