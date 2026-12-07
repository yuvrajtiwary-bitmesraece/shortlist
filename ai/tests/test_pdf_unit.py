"""The one-page resume PDF (spec 3.7), compiled for real with typst's embedded fonts."""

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
    doc = content()
    item = doc["sections"][0]["items"][0]
    doc["sections"][0]["items"] = [
        dict(item, org=f"Org {i}", bullets=[bullet(f"b{i}{k}", LONG, "e1") for k in range(4)])
        for i in range(jobs)
    ]
    return doc


def test_a_resume_renders_to_one_page_with_real_contact_details() -> None:
    rendered = renderer.render(draft.original_content(material()), header(), "+91 90000 00000")
    assert rendered.pdf.startswith(b"%PDF-")
    assert (rendered.pages, rendered.dropped, rendered.rerenders) == (1, 0, 0)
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
        "Published the tool at https://github.com/example-asha/ledger; 120 stars",
        "Example Institute of Technology",
        "Won first place at a 24-hour campus hackathon",
    ):
        assert expected in text, expected
    assert "[URL_1]" not in text
    assert "not a url" not in text  # only http(s) links go in the header


def test_user_text_is_never_read_as_typst_markup() -> None:
    tricky = 'Built #strong[x] with *stars*, _under_, $x$, @ref, <tag> and "quotes" \\ ok'
    doc = content(experience=[bullet("b1", tricky, "e1")])
    text = _text(renderer.render(doc, header(), "").pdf)
    assert '#strong[x] with *stars*, _under_, $x$, @ref, <tag> and "quotes" \\ ok' in text


def test_an_overlong_resume_drops_its_lowest_lines_to_fit() -> None:
    doc = _many_jobs(6)  # 24 long bullets: two pages
    rendered = renderer.render(doc, header(), "")
    assert rendered.pages == 1
    assert rendered.dropped == 4 and rendered.rerenders == 2
    kept = [len(i["bullets"]) for i in items(rendered.content, "experience")]
    assert kept == [4, 4, 3, 3, 3, 3]  # from the end of the longest entries
    assert len(items(doc, "experience")[0]["bullets"]) == 4  # input not mutated


def test_rendering_gives_up_after_three_rerenders() -> None:
    rendered = renderer.render(_many_jobs(10), header(), "")
    assert (rendered.pages, rendered.dropped, rendered.rerenders) == (2, 6, 3)


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (("Asha Verma", "Zeta (India) Pvt. Ltd.", "SDE-1 / Backend"),
         "Asha_Verma_Zeta_India_Pvt_Ltd_SDE_1_Backend.pdf"),
        (("Zoë Ångström", "Café", ""), "Zoe_Angstrom_Cafe.pdf"),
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
        {"url": "https://github.com/example-asha/ledger", "text": "github.com/example-asha/ledger"},
        {"url": "https://ledger.example.com", "text": "ledger.example.com"},
    ]
    words = set(_text(renderer.render(doc, header(), "").pdf).split())
    assert {"github.com/example-asha/ledger", "ledger.example.com"} <= words
