# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The review screen's data and templates, and share-link checks that need no database."""

import uuid
from types import SimpleNamespace
from typing import Any

from django.template.loader import render_to_string
from django.test import Client, RequestFactory

from shortlist.resumes import review
from shortlist.resumes.models import ResumeVersion
from shortlist.resumes.review import Segment, word_diff

E1, E2, OTHER = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())


def _bullet(bullet_id: str, text: str, original: str, cites: list[str]) -> dict[str, Any]:
    return {
        "id": bullet_id,
        "text": text,
        "evidence_ids": cites,
        "source_id": cites[0],
        "original_text": original,
        "change": "none" if text == original else "edited",
        "note": "",
    }


CONTENT: dict[str, Any] = {
    "sections": [
        {
            "kind": "experience",
            "items": [
                {
                    "entry_id": "x",
                    "org": "Acme Payments",
                    "title": "Backend Intern",
                    "location": "Pune",
                    "start": "Jan 2025",
                    "end": "Jun 2025",
                    "bullets": [
                        _bullet(
                            "b1",
                            "Cut ledger API latency from 420 ms to 180 ms",
                            "Cut p95 latency of the ledger API from 420 ms to 180 ms",
                            [E1, OTHER],
                        ),
                        _bullet("b2", "Wrote pytest suites", "Wrote pytest suites", [E2]),
                    ],
                }
            ],
        },
        {"kind": "projects", "items": []},
    ],
    "skills": ["Python", "Django"],
}


def test_word_diff_marks_removed_and_added_words() -> None:
    assert word_diff("Cut p95 latency of the API", "Cut the API latency") == [
        Segment("same", "Cut"),
        Segment("del", "p95 latency of"),
        Segment("same", "the API"),
        Segment("ins", "latency"),
    ]
    assert word_diff("same words", "same words") == [Segment("same", "same words")]


def test_build_shows_only_the_users_evidence_and_their_last_choices() -> None:
    evidence = {E1: SimpleNamespace(text="Evidence one", source_ref="Experience › Acme")}
    sections = review.build(
        CONTENT,
        evidence,
        warnings={"b2": ['"Kafka" isn\'t in the evidence it cites.']},
        decisions={"b2": {"action": "edit", "text": "Wrote Kafka tests"}, "b1": {"action": "x"}},
    )
    (section,) = sections  # empty sections are left out
    assert section.title == "Experience"
    (item,) = section.items
    assert item.heading == "Backend Intern, Acme Payments"
    assert item.detail == "Pune · Jan 2025 – Jun 2025"
    b1, b2 = item.bullets
    assert b1.changed and b1.diff[0] == Segment("same", "Cut")
    assert [e.text for e in b1.evidence] == ["Evidence one"]  # OTHER isn't the user's
    assert (b1.action, b1.edit_text) == ("keep", b1.text)  # an unknown action is "keep"
    assert not b2.changed and b2.diff == []
    assert (b2.action, b2.edit_text) == ("edit", "Wrote Kafka tests")
    assert b2.warnings == ['"Kafka" isn\'t in the evidence it cites.']
    assert review.evidence_ids(CONTENT) == {E1, E2, OTHER}


def test_other_entries_are_shown_under_the_resumes_own_headings() -> None:
    def other(section: str, title: str, org: str = "") -> dict[str, Any]:
        bullets = [_bullet(f"b-{title}", "Fixed a leak", "Fixed a leak", [E1])]
        return {"section": section, "title": title, "org": org, "start": "2025", "end": "",
                "links": [], "bullets": bullets}  # fmt: skip

    content = {
        "sections": [
            *CONTENT["sections"],
            {
                "kind": "other",
                "items": [
                    other("Open Source", "Contributor", "Example HTTP Toolkit"),
                    other("Publications", "A Study of Retry Storms"),
                    other("open  source", "Maintainer"),
                ],
            },
        ]
    }
    sections = review.build(content, {}, warnings={}, decisions={})
    assert [(s.title, [i.heading for i in s.items]) for s in sections] == [
        ("Experience", ["Backend Intern, Acme Payments"]),
        ("Open Source", ["Contributor, Example HTTP Toolkit", "Maintainer"]),
        ("Publications", ["A Study of Retry Storms"]),
    ]
    assert sections[1].items[0].detail == "2025"


def _review_html(**extra: Any) -> str:
    request = RequestFactory().get("/")
    evidence = {E1: SimpleNamespace(text="Evidence <b>one</b>", source_ref="Experience")}
    warnings = extra.pop("warnings", {})
    sections = review.build(CONTENT, evidence, warnings, extra.pop("decisions", {}))
    context = {
        "closed": False,
        "run": SimpleNamespace(id=uuid.uuid4()),
        "question": {"question": "Check each line, then approve your resume."},
        "sections": sections,
        "reworded": review.reworded(sections),
        "skills": CONTENT["skills"],
        "warnings": warnings,
    }
    return render_to_string("resumes/_review.html", context, request=request)


def test_review_template_renders_diff_choices_and_escapes_text() -> None:
    html = _review_html()
    assert (
        '<del class="diff-del">p95 latency of the</del> ledger API '
        '<ins class="diff-ins">latency</ins>'
    ) in html
    assert 'name="decision-b1" value="original"' in html
    assert 'name="decision-b2" value="original"' not in html  # unchanged: nothing to revert
    assert 'name="decision-b1" value="keep" checked' in html
    assert "Evidence &lt;b&gt;one&lt;/b&gt;" in html
    assert 'data-action="approve"' in html
    assert "confirm_unproven" not in html
    assert "1 line reworded" in html


def test_reworded_counts_only_changed_lines() -> None:
    sections = review.build(CONTENT, {}, warnings={}, decisions={})
    assert review.reworded(sections) == 1
    assert review.reworded([]) == 0


def test_review_template_with_warnings_asks_for_confirmation() -> None:
    html = _review_html(
        warnings={"b2": ["x"]}, decisions={"b2": {"action": "edit", "text": "Wrote <i>tests</i>"}}
    )
    assert 'name="confirm_unproven"' in html
    assert 'name="decision-b2" value="edit" checked' in html
    assert "Wrote &lt;i&gt;tests&lt;/i&gt;</textarea>" in html
    assert "Not found in your sources: x" in html


def test_closed_review_says_so() -> None:
    html = render_to_string("resumes/_review.html", {"closed": True})
    assert "nothing to review" in html and "<form" not in html


def _card_html(version: ResumeVersion, share_url: str) -> str:
    request = RequestFactory().get("/")
    return render_to_string(
        "resumes/_card.html", {"resume": version, "share_url": share_url}, request=request
    )


def test_card_has_download_share_and_revoke() -> None:
    version = ResumeVersion(
        id=uuid.uuid4(),
        pdf_path="u/v/Asha_Verma_Zeta_Backend.pdf",
        pages=1,
        share_token="A" * 22,
        share_enabled=True,
    )
    html = _card_html(version, "https://shortlist.example/r/" + "A" * 22)
    assert "Asha_Verma_Zeta_Backend.pdf" in html
    assert f'href="/resumes/{version.id}/pdf"' in html
    assert 'value="https://shortlist.example/r/AAAAAAAAAAAAAAAAAAAAAA"' in html
    assert f'hx-post="/resumes/{version.id}/revoke"' in html
    assert "pages:" not in html
    version.share_enabled, version.pages = False, 2
    html = _card_html(version, "")
    assert "The share link is revoked" in html and "hx-post" not in html
    assert "2 pages" in html
    assert render_to_string("resumes/_card.html", {"resume": None}).strip() == ""


def test_malformed_share_tokens_are_not_found_and_never_indexed(client: Client) -> None:
    for token in ("short", "A" * 23, "A" * 21 + "!"):
        response = client.get(f"/r/{token}")
        assert response.status_code == 404, token
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        assert response["Cache-Control"] == "no-store"
        assert response["Referrer-Policy"] == "no-referrer"
