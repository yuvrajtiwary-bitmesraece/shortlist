# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Other resume sections (open source, publications, leadership, …): read, drafted,
checked and printed under the resume's own heading, never left out."""

import io
from typing import Any

from pypdf import PdfReader

from shortlist_ai.graphs.application import draft, review
from shortlist_ai.pdf import renderer
from shortlist_ai.profile.extract import not_verbatim
from shortlist_ai.profile.schema import ProfileExtraction
from shortlist_ai.resumes.content import drop_lowest_bullet, items, iter_bullets
from shortlist_ai.verify.critic import critique

from .resume_data import bullet, content, header, material

X3 = "00000000-0000-7000-8000-0000000000a3"
E8 = "00000000-0000-7000-8000-000000000008"
PATCH = "Fixed a connection-pool leak in the retry middleware; the patch was merged upstream"


def _material() -> dict[str, Any]:
    """The shared material plus one open-source entry, x3, with bullet e8."""
    found = material()
    found["entries"].append(
        {
            "short": "x3",
            "id": X3,
            "kind": "other",
            "section": "Open Source",
            "org": "Example HTTP Toolkit",
            "title": "Contributor",
            "location": "",
            "start": "Jan 2025",
            "end": "Present",
            "tech": [],
            "url": "https://github.com/example/toolkit/pull/42",
            "links": ["https://github.com/example/toolkit/pull/42"],
            "bullets": ["e8"],
        }
    )
    found["evidence"].append(
        {
            "short": "e8",
            "id": E8,
            "entry_id": X3,
            "source_ref": "Open Source › Contributor › bullet 1",
            "text": PATCH,
        }
    )
    return found


def _other_item(section: str, title: str, bullets: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "entry_id": X3,
        "section": section,
        "title": title,
        "org": "Example HTTP Toolkit",
        "start": "Jan 2025",
        "end": "Present",
        "links": ["https://github.com/example/toolkit/pull/42"],
        "bullets": bullets,
    }


def _with_other(*others: dict[str, Any]) -> dict[str, Any]:
    doc = content()
    doc["sections"].append({"kind": "other", "items": list(others)})
    return doc


def test_extraction_reads_other_sections_and_checks_their_bullets() -> None:
    extraction = ProfileExtraction.model_validate(
        {
            "other": [
                {
                    "section": "Open Source",
                    "title": "Contributor",
                    "org": "Example HTTP Toolkit",
                    "links": ["[URL_4]"],
                    "bullets": [PATCH, "Mentored 3 newcomers through their first pull requests"],
                }
            ]
            * 25
        }
    )
    assert len(extraction.other) == 20
    assert extraction.other[0].section == "Open Source"
    text = f"OPEN SOURCE\nContributor, Example HTTP Toolkit [URL_4]\n• {PATCH}\n"
    flagged = not_verbatim(extraction, text)
    assert PATCH not in flagged
    assert "Mentored 3 newcomers through their first pull requests" in flagged


def test_the_model_sees_an_other_entry_with_its_heading() -> None:
    prompt = draft.user_prompt({"title": "Backend Engineer"}, [], _material(), [])
    assert "x3 other (Open Source): Contributor, Example HTTP Toolkit" in prompt.splitlines()
    assert f"  e8: {PATCH}" in prompt.splitlines()


def test_a_chosen_other_entry_keeps_its_heading_dates_and_links() -> None:
    output = draft.Draft.model_validate(
        {
            "entries": [
                {"id": "x3", "bullets": [{"source": "e8"}, {"source": "e1"}]},
                {"id": "x1", "bullets": [{"source": "e1"}]},
            ],
            "skills": ["Python"],
        }
    )
    resolved = draft.resolve(output, _material())
    [other] = items(resolved, "other")
    assert other == {
        "entry_id": X3,
        "section": "Open Source",
        "title": "Contributor",
        "org": "Example HTTP Toolkit",
        "start": "Jan 2025",
        "end": "Present",
        "links": ["https://github.com/example/toolkit/pull/42"],
        "bullets": [other["bullets"][0]],  # e1 belongs to another entry: dropped
    }
    assert other["bullets"][0]["text"] == PATCH
    assert other["bullets"][0]["source_id"] == E8


def test_the_critic_and_settle_only_stop_runaway_other_sections() -> None:
    def seven() -> list[dict[str, Any]]:
        return [bullet(f"b{n}", f"Fixed bug number {n} in the toolkit", "e1") for n in range(7)]

    doc = _with_other(*(_other_item("Open Source", f"Fix {n}", seven()) for n in range(16)))
    assert critique(doc, [], set())["budget"][:2] == [
        "16 other entries; keep at most 15.",
        "7 bullets under Fix 0; keep at most 6.",
    ]
    settled = review.settle(doc, {"bullets": {}}, {})
    assert [o["title"] for o in items(settled, "other")] == [f"Fix {n}" for n in range(15)]
    assert all(len(o["bullets"]) <= 6 for o in items(settled, "other"))
    assert sum(1 for _ in iter_bullets(settled)) == 40


def test_page_fit_trims_other_bullets_first_and_drops_whole_entries_last() -> None:
    doc = content(
        experience=[bullet("b1", "Built a", "e1"), bullet("b2", "Built b", "e1")],
        projects=[bullet("b3", "Built c", "e4"), bullet("b4", "Built d", "e4")],
    )
    doc["sections"].append(
        {
            "kind": "other",
            "items": [
                _other_item(
                    "Open Source",
                    "Contributor",
                    [bullet("b5", "Fixed e", "e1"), bullet("b6", "Fixed f", "e1")],
                )
            ],
        }
    )
    assert drop_lowest_bullet(doc)  # a three-way tie: the other entry goes first
    assert [b["id"] for _, _, b in iter_bullets(doc)] == ["b1", "b2", "b3", "b4", "b5"]
    while items(doc, "projects") or doc["achievements"]:
        assert drop_lowest_bullet(doc)
    assert [o["title"] for o in items(doc, "other")] == ["Contributor"]
    assert drop_lowest_bullet(doc) and items(doc, "other") == []


def test_the_pdf_prints_each_heading_once_with_its_entries() -> None:
    doc = _with_other(
        _other_item("Open Source", "Contributor", [bullet("b5", PATCH, "e1")]),
        _other_item("Publications", "A Study of Retry Storms", []),
        _other_item("open source", "Maintainer", []),
    )
    data = renderer.document(doc, header(), "")
    assert [s["heading"] for s in data["other"]] == ["Open Source", "Publications"]
    contributor, maintainer = data["other"][0]["items"]
    # With bullets: the organisation in bold, the role in italics, the dates on the right.
    assert (contributor["name"], contributor["sub"]) == ("Example HTTP Toolkit", ["Contributor"])
    assert contributor["dates"] == "Jan 2025 – Present"
    assert contributor["links"] == [
        {"url": "https://github.com/example/toolkit/pull/42", "label": "PR #42"}
    ]
    # Without: one line as the resume wrote it, its link labelled.
    assert "".join(r["t"] for r in maintainer["line"]) == (
        "Maintainer, Example HTTP Toolkit (Jan 2025 – Present) | PR #42"
    )
    pdf = renderer.render(doc, header(), "").pdf
    text = " ".join(" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(pdf)).pages)
    assert text.count("OPEN SOURCE") == 1
    assert "PUBLICATIONS" in text and "A Study of Retry Storms" in text
    assert "Example HTTP Toolkit" in text and "Contributor" in text


def test_content_saved_before_other_sections_still_renders() -> None:
    data = renderer.document(content(), header(), "")
    assert data["other"] == []
