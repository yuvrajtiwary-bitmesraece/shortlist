# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from datetime import UTC, datetime, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile

from shortlist.common.ratelimit import RESUME_UPLOADS, Limit, window_start
from shortlist.profiles import forms
from shortlist.profiles.services import _year, education_text, other_text
from tests.pdfs import make_pdf


def test_lines_drop_bullet_symbols_and_blanks() -> None:
    assert forms._lines("• Built X\n\n  - Shipped Y  \n* Led Z\n▪ Won W") == [
        "Built X",
        "Shipped Y",
        "Led Z",
        "Won W",
    ]


def test_lines_know_the_bullets_word_and_templates_use() -> None:
    lines = "➢ Built X\n\uf0b7 Shipped Y\no Led Z\n– Won W\n✓ Ran V\norganised U\no-ring T"
    assert forms._lines(lines) == [
        "Built X",
        "Shipped Y",
        "Led Z",
        "Won W",
        "Ran V",
        "organised U",
        "o-ring T",
    ]


def test_items_split_on_commas_and_lines_without_duplicates() -> None:
    assert forms._items("Python, Django\npython ,  SQL,,") == ["Python", "Django", "SQL"]


def test_items_keep_what_is_in_brackets_together() -> None:
    assert forms._items("AWS (EC2, S3, Lambda), Docker, Python (NumPy, Pandas)\nGit") == [
        "AWS (EC2, S3, Lambda)",
        "Docker",
        "Python (NumPy, Pandas)",
        "Git",
    ]
    assert forms._items("C++ (14, Go\nRust") == ["C++ (14", "Go", "Rust"]  # never closed


def test_upload_form_accepts_a_pdf_and_cleans_the_github_username() -> None:
    form = forms.ResumeUploadForm(
        data={"github_username": "https://github.com/octocat"},
        files={"resume": SimpleUploadedFile("cv.pdf", make_pdf(), "application/pdf")},
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["github_username"] == "octocat"
    assert form.cleaned_data["resume"].startswith(b"%PDF-")


def test_upload_form_rejects_other_files() -> None:
    form = forms.ResumeUploadForm(
        data={}, files={"resume": SimpleUploadedFile("cv.docx", b"PK\x03\x04", "application/zip")}
    )
    assert not form.is_valid()
    assert "isn't a PDF" in form.errors["resume"][0]


def test_formsets_keep_filled_forms_and_skip_blank_and_removed_ones() -> None:
    data = {
        "exp-TOTAL_FORMS": "3",
        "exp-INITIAL_FORMS": "2",
        "exp-MIN_NUM_FORMS": "0",
        "exp-MAX_NUM_FORMS": "20",
        "exp-0-title": "Intern",
        "exp-0-org": "Northwind",
        "exp-0-bullets": "• Built X\n• Shipped Y",
        "exp-1-title": "Old job",
        "exp-1-org": "Gone Inc",
        "exp-1-DELETE": "on",
        # exp-2 is the spare blank form
    }
    formset = forms.ExperienceFormSet(data, prefix="exp")
    assert formset.is_valid(), formset.errors
    kept = forms.kept(formset)
    assert [k["org"] for k in kept] == ["Northwind"]
    assert kept[0]["bullets"] == ["Built X", "Shipped Y"]


def test_a_removed_form_may_be_invalid() -> None:
    data = {
        "edu-TOTAL_FORMS": "1",
        "edu-INITIAL_FORMS": "1",
        "edu-MIN_NUM_FORMS": "0",
        "edu-MAX_NUM_FORMS": "10",
        "edu-0-school": "",  # required, but the form is being removed
        "edu-0-DELETE": "on",
    }
    formset = forms.EducationFormSet(data, prefix="edu")
    assert formset.is_valid()
    assert forms.kept(formset) == []


def test_other_entries_need_a_heading_and_a_title_and_clean_their_links() -> None:
    data = {
        "oth-TOTAL_FORMS": "3",
        "oth-INITIAL_FORMS": "2",
        "oth-MIN_NUM_FORMS": "0",
        "oth-MAX_NUM_FORMS": "20",
        "oth-0-section": "Open Source",
        "oth-0-title": "Contributor",
        "oth-0-links": "github.com/example/toolkit/pull/42\nhttps://github.com/example/toolkit/pull/42",
        "oth-0-bullets": "• Fixed a leak",
        "oth-1-section": "Leadership",
        "oth-1-title": "",
        "oth-1-links": "not a link",
    }
    formset = forms.OtherFormSet(data, prefix="oth")
    assert not formset.is_valid()
    assert formset.errors[1] == {
        "title": ["This field is required."],
        "links": ["not a link isn't a web address."],
    }
    data["oth-1-title"], data["oth-1-links"] = "Mentor, coding club", ""
    formset = forms.OtherFormSet(data, prefix="oth")
    assert formset.is_valid(), formset.errors
    first, second = forms.kept(formset)
    assert first["links"] == ["https://github.com/example/toolkit/pull/42"]  # one, not two
    assert first["bullets"] == ["Fixed a leak"]
    assert (second["section"], second["bullets"], second["links"]) == ("Leadership", [], [])


def test_an_other_entry_without_bullets_is_its_own_evidence_line() -> None:
    entry = {"section": "Publications", "title": "A Study of Retry Storms", "org": "Workshop",
             "start": "", "end": "2025"}  # fmt: skip
    assert other_text(entry) == "Publications: A Study of Retry Storms, Workshop, 2025"
    assert other_text({"section": "Leadership", "title": "Mentor"}) == "Leadership: Mentor"


def test_education_evidence_text_uses_only_confirmed_fields() -> None:
    edu = {
        "school": "Example Institute",
        "degree": "B.Tech",
        "field": "CSE",
        "start": "2021",
        "end": "2025",
        "score": "CGPA 8.4",
    }
    assert education_text(edu) == "B.Tech in CSE, Example Institute, 2021 – 2025, CGPA 8.4"
    assert education_text({"school": "City School", "end": "2021"}) == "City School, 2021"


def test_graduation_year_is_the_last_year_in_the_end_date() -> None:
    assert _year("May 2025") == 2025
    assert _year("2021 - 2025") == 2025
    assert _year("Present") is None
    assert _year(None) is None


def test_daily_windows_start_at_midnight_utc() -> None:
    now = datetime(2026, 12, 6, 23, 59, tzinfo=UTC)
    assert window_start(RESUME_UPLOADS, now) == datetime(2026, 12, 6, tzinfo=UTC)
    minute = Limit("x", 30, timedelta(minutes=1))
    assert window_start(minute, now) == datetime(2026, 12, 6, 23, 59, tzinfo=UTC)
