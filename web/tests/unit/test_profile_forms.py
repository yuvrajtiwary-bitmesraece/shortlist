from datetime import UTC, datetime, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile

from shortlist.common.ratelimit import RESUME_UPLOADS, Limit, window_start
from shortlist.profiles import forms
from shortlist.profiles.services import _year, education_text
from tests.pdfs import make_pdf


def test_lines_drop_bullet_symbols_and_blanks() -> None:
    assert forms._lines("• Built X\n\n  - Shipped Y  \n* Led Z\n▪ Won W") == [
        "Built X",
        "Shipped Y",
        "Led Z",
        "Won W",
    ]


def test_items_split_on_commas_and_lines_without_duplicates() -> None:
    assert forms._items("Python, Django\npython ,  SQL,,") == ["Python", "Django", "SQL"]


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
