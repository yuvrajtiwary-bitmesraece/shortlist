# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Onboarding end to end: upload → masked AI call → confirm → entries + evidence → index.
The AI service and GitHub are mocked with respx. Needs Postgres (CI)."""

import copy
import hashlib
import html
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.models import F
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.common.models import RateCounter
from shortlist.keys import services as keys
from shortlist.outreach import brief
from shortlist.profiles import contact, github, pdf
from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry, ResumeUpload
from shortlist.profiles.services import READER_VERSION, owner_contact
from shortlist.runs import ai_client
from tests.pdfs import RESUME_LINES, blank_pdf, make_pdf

pytestmark = pytest.mark.django_db

AI = "http://ai.test"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "github"
B1 = "Built an order-tracking API in Django REST Framework serving 2,000 daily users"
B2 = "Reduced nightly ETL runtime by 35% by batching upsert queries in PostgreSQL"
P1 = "Shipped a habit tracker PWA with offline sync"
O1 = "Fixed a connection-pool leak in the retry middleware; the patch was merged upstream"

EXTRACTION: dict[str, Any] = {
    "profile": {
        "city": "Pune, India",
        "education": [
            {
                "school": "Example Institute of Technology",
                "degree": "B.Tech",
                "field": "Computer Science",
                "start": "2021",
                "end": "2025",
                "score": "CGPA 8.4/10",
            }
        ],
        "experiences": [
            {
                "org": "Northwind Labs",
                "title": "Software Engineering Intern",
                "location": None,
                "start": "Jan 2025",
                "end": "Jun 2025",
                "bullets": [B1, B2],
            }
        ],
        "projects": [
            {
                "name": "Habit Tracker",
                "tech": ["React", "FastAPI"],
                "bullets": [P1],
                "link": "[URL_2]",  # how readings before version 2 named it
            }
        ],
        "skills": ["Python", "TypeScript", "SQL"],
        "skill_lines": ["Languages: Python, TypeScript, SQL"],
        "achievements": [],
        "other": [
            {
                "section": "Open Source",
                "title": "Contributor",
                "org": "Example HTTP Toolkit",
                "start": "Jan 2025",
                "end": "Present",
                "links": ["[URL_2]"],
                "bullets": [O1],
            }
        ],
    },
    "not_verbatim": [P1],  # pretend the model changed this line
    "model": "fake",
}


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.account@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture
def ai() -> Any:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{AI}/v1/profile/extract", name="extract").respond(json=EXTRACTION)
        yield mock


def upload(client: Client, data: bytes | None = None, **extra: Any) -> Any:
    pdf = SimpleUploadedFile("cv.pdf", data or make_pdf(), "application/pdf")
    return client.post("/onboarding/resume", {"resume": pdf, "github_username": ""}, **extra)


def confirm_data(**overrides: str) -> dict[str, str]:
    data = {
        "full_name": "Asha Verma",
        "contact_email": "asha.verma@example.com",
        "phone": "+91 98765 43210",
        "city": "Pune",
        "linkedin": "",
        "github_username": "ashav-test",
        "portfolio": "",
        "grad_year": "2025",
        "years_experience": "0",
        "skills": "Python, TypeScript, SQL",
        "skill_lines": "Languages: Python, TypeScript, SQL",
        "achievements": "Finalist, Example Hackathon 2024",
        "edu-TOTAL_FORMS": "2",
        "edu-INITIAL_FORMS": "1",
        "edu-MIN_NUM_FORMS": "0",
        "edu-MAX_NUM_FORMS": "10",
        "edu-0-school": "Example Institute of Technology",
        "edu-0-degree": "B.Tech",
        "edu-0-field": "Computer Science",
        "edu-0-location": "Pune",
        "edu-0-start": "2021",
        "edu-0-end": "2025",
        "edu-0-score": "CGPA 8.4/10",
        "exp-TOTAL_FORMS": "2",
        "exp-INITIAL_FORMS": "1",
        "exp-MIN_NUM_FORMS": "0",
        "exp-MAX_NUM_FORMS": "20",
        "exp-0-title": "Software Engineering Intern",
        "exp-0-org": "Northwind Labs",
        "exp-0-start": "Jan 2025",
        "exp-0-end": "Jun 2025",
        "exp-0-bullets": f"• {B1}\n• {B2} (ask asha.verma@example.com)",
        "proj-TOTAL_FORMS": "2",
        "proj-INITIAL_FORMS": "1",
        "proj-MIN_NUM_FORMS": "0",
        "proj-MAX_NUM_FORMS": "20",
        "proj-0-name": "Habit Tracker",
        "proj-0-tech": "React, FastAPI",
        "proj-0-start": "Mar 2024",
        "proj-0-end": "May 2024",
        "proj-0-links": "\n".join(
            ["https://habits-demo.vercel.app", "github.com/ashav-test/habits"]
        ),
        "proj-0-bullets": f"{P1}; demo at https://habits-demo.vercel.app",
        "oth-TOTAL_FORMS": "3",
        "oth-INITIAL_FORMS": "2",
        "oth-MIN_NUM_FORMS": "0",
        "oth-MAX_NUM_FORMS": "20",
        "oth-0-section": "Open Source",
        "oth-0-title": "Contributor",
        "oth-0-org": "Example HTTP Toolkit",
        "oth-0-start": "Jan 2025",
        "oth-0-end": "Present",
        "oth-0-links": "github.com/example/toolkit/pull/42",
        "oth-0-bullets": f"• {O1}",
        "oth-1-section": "Publications",
        "oth-1-title": "A Study of Retry Storms",
        "oth-1-org": "Example Systems Workshop",
        "oth-1-end": "2025",
    }
    data.update(overrides)
    return data


def uploaded(client: Client) -> ResumeUpload:
    response = upload(client)
    assert response.status_code == 302, response.content
    return ResumeUpload.objects.get()


# --- Upload ---


def test_pages_need_sign_in(client: Client) -> None:
    for url in ("/onboarding/", "/onboarding/resume", "/onboarding/done"):
        response = client.get(url)
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]


def test_upload_masks_contact_details_before_the_ai_call(
    signed_in: Client, user: User, ai: Any
) -> None:
    data = make_pdf()
    response = upload(signed_in, data)

    upload_row = ResumeUpload.objects.get(user=user)
    assert response.status_code == 302
    assert response["Location"] == f"/onboarding/confirm/{upload_row.id}"

    sent = json.loads(ai["extract"].calls.last.request.content)["text"]
    for token in ("[NAME]", "[PHONE]", "[EMAIL]", "[URL_1]", "[URL_2]"):
        assert token in sent
    for secret in ("Asha", "VERMA", "98765", "asha.verma@", "github.com/ashav", "habits-demo"):
        assert secret not in sent

    profile = Profile.objects.get(user=user)
    assert profile.full_name == "Asha Verma"
    assert profile.contact_email == "asha.verma@example.com"
    assert profile.phone == "+91 98765 43210"
    assert "98765" not in profile.phone_enc  # encrypted at rest
    assert profile.github_username == "ashav-test"
    assert profile.onboarding_state == Profile.Onboarding.CONFIRM

    assert upload_row.sha256 == hashlib.sha256(data).hexdigest()
    assert upload_row.page_count == 1
    assert upload_row.url_map["[URL_2]"] == "https://habits-demo.vercel.app"
    assert upload_row.extraction == {**EXTRACTION, "reader": READER_VERSION}


def test_htmx_upload_redirects_with_a_header(signed_in: Client, ai: Any) -> None:
    response = upload(signed_in, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert response["HX-Redirect"].startswith("/onboarding/confirm/")


def test_the_same_file_again_skips_the_ai(signed_in: Client, ai: Any) -> None:
    first = upload(signed_in)
    second = upload(signed_in)
    assert ai["extract"].call_count == 1
    assert second["Location"] == first["Location"]
    assert ResumeUpload.objects.count() == 1


def test_the_same_file_is_read_again_once_reading_has_improved(
    signed_in: Client, user: User, ai: Any
) -> None:
    upload(signed_in)
    ResumeUpload.objects.update(extraction={**EXTRACTION, "reader": READER_VERSION - 1})
    upload(signed_in)
    assert ai["extract"].call_count == 2
    assert ResumeUpload.objects.get(user=user).extraction["reader"] == READER_VERSION


def test_the_same_file_after_another_brings_back_its_contact_details(
    signed_in: Client, user: User, ai: Any
) -> None:
    first = make_pdf()
    other = make_pdf(["RAVI KUMAR", "ravi.kumar@example.com | +91 91234 56789", *RESUME_LINES[2:]])
    upload(signed_in, first)
    upload(signed_in, other)
    assert Profile.objects.get(user=user).full_name == "Ravi Kumar"

    response = upload(signed_in, first, follow=True)
    profile = Profile.objects.get(user=user)
    assert (profile.full_name, profile.contact_email) == ("Asha Verma", "asha.verma@example.com")
    assert ai["extract"].call_count == 2  # the first file's reading is reused
    page = response.content.decode()
    assert "toast-warning" in page
    assert "This is the same PDF you uploaded on" in page


def _form(page: str) -> dict[str, str]:
    """The confirm form as a browser would send it back."""
    out = {}
    for tag in re.findall(r"<input[^>]*>", page):
        name = re.search(r'name="([^"]+)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name and 'type="checkbox"' not in tag:
            out[name[1]] = html.unescape(value[1]) if value else ""
    for name, value in re.findall(r'<textarea name="([^"]+)"[^>]*>(.*?)</textarea>', page, re.S):
        out[name] = html.unescape(value).removeprefix("\n")
    return out


def test_corrections_are_there_when_the_page_is_opened_again(
    signed_in: Client, user: User, ai: Any
) -> None:
    row = uploaded(signed_in)
    url = f"/onboarding/confirm/{row.id}"
    corrected = confirm_data(
        **{
            "full_name": "Asha K. Verma",
            "phone": "+91 91234 56789",
            "years_experience": "1.5",
            "exp-0-org": "Northwind Labs India",
            "exp-0-bullets": f"{B1} in three cities\n{B2}\nWrote the on-call guide",
            "proj-0-links": "https://habits-two.example.dev/app",
            "oth-0-links": "https://github.com/example/toolkit/pull/42",
        }
    )
    assert signed_in.post(url, corrected).status_code == 302
    assert url in signed_in.get("/onboarding/done").content.decode()  # "Edit these lines"

    # The same PDF again, to fix one more thing: it used to open on the first reading, and
    # saving it lost every correction.
    page = upload(signed_in, follow=True).content.decode()
    assert "seeing what you saved from it" in page and "This is what you saved last time" in page
    again = _form(page)
    for name, value in corrected.items():
        if "_FORMS" not in name:
            assert again[name] == value.replace("• ", ""), name
    assert again["edu-TOTAL_FORMS"] == "2"  # one, and a spare
    before = set(_lines(user))
    assert signed_in.post(url, again).status_code == 302
    assert set(_lines(user)) == before

    first = _form(signed_in.get(url, {"original": "1"}).content.decode())
    assert first["exp-0-org"] == "Northwind Labs" and first["exp-0-bullets"] == f"{B1}\n{B2}"


def _lines(user: User) -> list[str]:
    active = EvidenceItem.objects.filter(user=user, archived_at__isnull=True)
    return [f"{e.source_ref}: {e.text}" for e in active]


def test_another_resumes_page_opens_on_its_own_reading(
    signed_in: Client, user: User, ai: Any
) -> None:
    first = uploaded(signed_in)
    signed_in.post(f"/onboarding/confirm/{first.id}", confirm_data(**{"exp-0-org": "Edited"}))
    upload(signed_in, make_pdf([*RESUME_LINES, "One more line"]))
    second = ResumeUpload.objects.exclude(pk=first.pk).get()
    page = signed_in.get(f"/onboarding/confirm/{second.id}").content.decode()
    assert _form(page)["exp-0-org"] == "Northwind Labs"
    assert "This is what you saved last time" not in page


def test_the_default_brief_follows_a_new_resume(signed_in: Client, user: User, ai: Any) -> None:
    """It was written once and kept: every message named the job on the first resume."""

    def save(**overrides: str) -> str:
        row = uploaded(signed_in)
        signed_in.post(f"/onboarding/confirm/{row.id}", confirm_data(**overrides))
        profile = Profile.objects.get(user=user)
        return brief.ensure(user, profile)

    assert save() == "Ex-Software Engineering Intern @Northwind Labs"
    new_job = {"exp-0-title": "Software Engineer", "exp-0-org": "Globex", "exp-0-end": "Present"}
    assert save(**new_job) == "Software Engineer @Globex"
    Profile.objects.filter(user=user).update(brief_line="My own words")
    assert save() == "My own words"


def test_reading_a_saved_file_again_keeps_its_links(signed_in: Client, user: User, ai: Any) -> None:
    """The saved lines name links by the upload's `url_map`, also ones typed on the confirm
    screen, so another reading of the file mustn't replace it before it's saved."""
    row = uploaded(signed_in)
    typed = f"{P1}; notes at https://notes.example.dev/habits"
    signed_in.post(f"/onboarding/confirm/{row.id}", confirm_data(**{"proj-0-bullets": typed}))
    row.refresh_from_db()
    saved = dict(row.url_map)
    assert "https://notes.example.dev/habits" in saved.values()
    ResumeUpload.objects.update(extraction={**EXTRACTION, "reader": READER_VERSION - 1})
    upload(signed_in)
    row.refresh_from_db()
    assert ai["extract"].call_count == 2 and row.extraction["reader"] == READER_VERSION
    assert row.url_map == saved
    assert "https://notes.example.dev/habits" not in row.extraction["urls"].values()
    line = EvidenceItem.objects.get(user=user, archived_at__isnull=True, text__startswith=P1)
    shown = contact.unmask(line.text, owner_contact(user))
    assert shown == typed


def test_eleventh_upload_of_the_day_is_refused(signed_in: Client, user: User, ai: Any) -> None:
    for _ in range(10):
        ratelimit.hit(user, ratelimit.RESUME_UPLOADS)
    response = upload(signed_in)
    assert response.status_code == 200
    page = response.content.decode()
    assert "You&#x27;ve uploaded 10 resumes today" in page
    assert "Add your free Gemini key" in page and "/keys/gemini?next=" in page
    assert ai["extract"].call_count == 0


def test_your_own_gemini_key_reads_past_the_daily_limit(
    signed_in: Client, user: User, ai: Any
) -> None:
    for _ in range(10):
        ratelimit.hit(user, ratelimit.RESUME_UPLOADS)
    keys.save(user, "gemini", "gemini-own-key-not-real-1234", now=timezone.now())
    response = upload(signed_in)
    assert response.status_code == 302, response.content
    assert ai["extract"].call_count == 1
    sent = json.loads(ai["extract"].calls.last.request.content)
    assert sent["user_id"] == str(user.pk)  # the AI service reads it on the user's key
    used = RateCounter.objects.get(user=user, bucket=ratelimit.RESUME_UPLOADS.bucket)
    assert used.count == 10  # nothing more was counted


def test_an_admin_uploads_past_the_daily_limit(signed_in: Client, user: User, ai: Any) -> None:
    for _ in range(10):
        ratelimit.hit(user, ratelimit.RESUME_UPLOADS)  # used up before becoming an admin
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    response = upload(signed_in)
    assert response.status_code == 302, response.content
    assert ai["extract"].call_count == 1


def test_a_pdf_with_far_too_much_text_is_refused_before_it_is_worked_on(
    signed_in: Client, ai: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf, "extract_text", lambda data: pdf.PdfText("a." * 50_000, 1))
    monkeypatch.setattr(contact, "split_contact", lambda *a: pytest.fail("it was worked on"))
    assert "more text than we can read" in upload(signed_in).content.decode()
    assert not ResumeUpload.objects.exists()


def test_a_scanned_pdf_shows_the_spec_message(signed_in: Client, ai: Any) -> None:
    response = upload(signed_in, blank_pdf())
    assert "Export your resume as a text PDF" in response.content.decode()
    assert ai["extract"].call_count == 0


def test_ai_busy_is_a_plain_message_and_saves_nothing(signed_in: Client, ai: Any) -> None:
    ai["extract"].respond(status_code=429, json={})  # no detail: the platform's own 429
    response = upload(signed_in)
    assert response.status_code == 200
    assert ai_client.BUSY.replace("'", "&#x27;") in response.content.decode()
    assert not ResumeUpload.objects.exists()


def test_a_reading_that_failed_isnt_counted(signed_in: Client, user: User, ai: Any) -> None:
    ai["extract"].respond(status_code=429, json={})
    upload(signed_in)
    counted = RateCounter.objects.filter(user=user, bucket=ratelimit.RESUME_UPLOADS.bucket)
    assert not counted.filter(count__gt=0).exists()  # the 10 a day are for real readings


def test_a_free_run_used_while_the_resume_is_read_stays_used(
    signed_in: Client, user: User, ai: Any
) -> None:
    before = Profile.objects.get_or_create(user=user)[0].trial_runs_left

    def another_tab_starts_a_run(request: httpx.Request) -> httpx.Response:
        Profile.objects.filter(user=user).update(trial_runs_left=F("trial_runs_left") - 1)
        return httpx.Response(200, json=EXTRACTION)

    ai["extract"].mock(side_effect=another_tab_starts_a_run)
    assert upload(signed_in).status_code == 302
    profile = Profile.objects.get(user=user)
    assert profile.trial_runs_left == before - 1  # saving the contact details kept it
    assert profile.onboarding_state == Profile.Onboarding.CONFIRM


# --- Confirm ---


def test_confirm_shows_real_values_and_flags_changed_lines(signed_in: Client, ai: Any) -> None:
    upload_row = uploaded(signed_in)
    page = signed_in.get(f"/onboarding/confirm/{upload_row.id}").content.decode()
    assert 'value="Asha Verma"' in page
    assert "https://habits-demo.vercel.app</textarea>" in page  # [URL_2] resolved for the owner
    assert 'value="Pune, India"' in page  # the city the model read from the header
    assert B1 in page
    assert "Not word for word in your PDF" in page
    assert 'value="2025"' in page  # graduation year from the education end date
    # Open source has its own block, with its heading and link filled in.
    assert 'value="Open Source"' in page
    assert O1 in page
    assert page.count("https://habits-demo.vercel.app</textarea>") == 2


def test_confirm_saves_entries_and_masked_evidence(signed_in: Client, user: User, ai: Any) -> None:
    upload_row = uploaded(signed_in)
    response = signed_in.post(f"/onboarding/confirm/{upload_row.id}", confirm_data())
    assert response.status_code == 302
    assert response["Location"] == "/onboarding/done"

    kinds = sorted(ProfileEntry.objects.filter(user=user).values_list("kind", flat=True))
    assert kinds == ["education", "experience", "other", "other", "project"]

    items = {e.source_ref: e for e in EvidenceItem.objects.filter(user=user)}
    assert set(items) == {
        "Education › Example Institute of Technology",
        "Experience › Northwind Labs › bullet 1",
        "Experience › Northwind Labs › bullet 2",
        "Projects › Habit Tracker › bullet 1",
        "Open Source › Contributor › bullet 1",
        "Publications › A Study of Retry Storms",
        "Skills › line 1",
        "Achievements › 1",
    }
    assert items["Experience › Northwind Labs › bullet 1"].text == B1  # verbatim
    # Contact details typed on the confirm screen are masked before storage.
    assert items["Experience › Northwind Labs › bullet 2"].text == f"{B2} (ask [EMAIL])"
    assert items["Projects › Habit Tracker › bullet 1"].text == f"{P1}; demo at [URL_2]"
    assert items["Projects › Habit Tracker › bullet 1"].url == "https://habits-demo.vercel.app"
    project = ProfileEntry.objects.get(user=user, kind="project")
    assert project.links == [
        "https://habits-demo.vercel.app",
        "https://github.com/ashav-test/habits",  # typed without https://
    ]
    assert project.url == project.links[0]
    assert (project.start_date, project.end_date) == ("Mar 2024", "May 2024")
    school = ProfileEntry.objects.get(user=user, kind="education")
    assert school.location == "Pune"
    assert items["Education › Example Institute of Technology"].text == (
        "B.Tech in Computer Science, Example Institute of Technology, 2021 – 2025, CGPA 8.4/10"
    )
    assert items["Skills › line 1"].source == "resume_skills"
    # Other sections: bullets are evidence of their entry; an entry without bullets is
    # one evidence line of its own, not tied to the entry.
    source = ProfileEntry.objects.get(user=user, kind="other", section="Open Source")
    assert (source.title, source.org, source.start_date, source.end_date) == (
        "Contributor",
        "Example HTTP Toolkit",
        "Jan 2025",
        "Present",
    )
    assert source.links == ["https://github.com/example/toolkit/pull/42"]
    assert items["Open Source › Contributor › bullet 1"].text == O1
    assert items["Open Source › Contributor › bullet 1"].entry_id == source.id
    paper = items["Publications › A Study of Retry Storms"]
    assert paper.text == "Publications: A Study of Retry Storms, Example Systems Workshop, 2025"
    assert paper.entry_id is None

    profile = Profile.objects.get(user=user)
    assert profile.onboarding_state == Profile.Onboarding.DONE
    assert (profile.college_name, profile.degree, profile.grad_year) == (
        "Example Institute of Technology",
        "B.Tech",
        2025,
    )
    assert profile.skills == ["Python", "TypeScript", "SQL"]
    upload_row.refresh_from_db()
    assert upload_row.confirmed_at is not None


def test_the_evidence_page_shows_the_owner_real_links(
    signed_in: Client, user: User, ai: Any
) -> None:
    """Stored masked, shown to its owner with the real values back in (ADR 0004)."""
    upload_row = uploaded(signed_in)
    signed_in.post(f"/onboarding/confirm/{upload_row.id}", confirm_data())
    page = signed_in.get("/onboarding/done").content.decode()
    assert "[URL_2]" not in page and "[EMAIL]" not in page
    assert 'href="https://habits-demo.vercel.app"' in page and ">habits-demo.vercel.app</a>" in page
    assert "Northwind Labs" in page  # lines grouped under their entry
    assert "2 lines" in page


def test_confirm_errors_are_shown_and_nothing_is_saved(
    signed_in: Client, user: User, ai: Any
) -> None:
    upload_row = uploaded(signed_in)
    response = signed_in.post(
        f"/onboarding/confirm/{upload_row.id}", confirm_data(full_name="", **{"exp-0-org": ""})
    )
    assert response.status_code == 200
    assert response.content.decode().count("This field is required.") == 2
    assert not EvidenceItem.objects.filter(user=user).exists()


def test_long_resume_lines_are_saved_whole(signed_in: Client, user: User, ai: Any) -> None:
    paper = "A Study of Retry Storms in Shared Free-Tier Model Serving, " * 6  # ~350 chars
    school = "Example Institute of Technology and Science, " * 6
    upload_row = uploaded(signed_in)
    response = signed_in.post(
        f"/onboarding/confirm/{upload_row.id}",
        confirm_data(**{"oth-1-title": paper.strip(), "edu-0-school": school.strip()}),
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    assert ProfileEntry.objects.get(user=user, title=paper.strip()).section == "Publications"
    assert Profile.objects.get(user=user).college_name == school.strip()


def test_reconfirming_archives_old_resume_evidence_keeps_github_and_reuses_vectors(
    signed_in: Client, user: User, ai: Any
) -> None:
    upload_row = uploaded(signed_in)
    url = f"/onboarding/confirm/{upload_row.id}"
    signed_in.post(url, confirm_data())
    first = EvidenceItem.objects.get(user=user, text=B1)
    EvidenceItem.objects.filter(id=first.id).update(embedding=[0.1] * 768, embedding_model="m1")
    gh = EvidenceItem.objects.create(
        user=user, source="github_repo", source_ref="https://github.com/x/y", text="y: z"
    )

    signed_in.post(url, confirm_data(achievements=""))

    first.refresh_from_db()
    assert first.archived_at is not None  # still there, so old citations resolve
    # Its vector went once copied: archived evidence is never searched (delta 2026-12-09).
    assert first.embedding is None and first.embedding_model == ""
    active = EvidenceItem.objects.filter(user=user, archived_at__isnull=True)
    assert active.filter(text=B1).get().embedding_model == "m1"  # vector copied, not re-bought
    assert active.filter(text=B2 + " (ask [EMAIL])").get().embedding_model == ""
    assert not active.filter(source_ref="Achievements › 1").exists()
    assert active.filter(id=gh.id).exists()  # GitHub evidence is kept
    assert ProfileEntry.objects.filter(user=user, archived_at__isnull=True).count() == 5


def test_other_users_cannot_open_my_upload(client: Client, user: User, ai: Any) -> None:
    client.force_login(user)
    upload_row = uploaded(client)
    intruder = User.objects.create_user("intruder@example.com")
    client.force_login(intruder)
    url = f"/onboarding/confirm/{upload_row.id}"
    assert client.get(url).status_code == 404
    assert client.post(url, confirm_data()).status_code == 404
    assert not EvidenceItem.objects.exists()


def test_onboarding_sends_people_to_their_step(signed_in: Client, ai: Any) -> None:
    assert signed_in.get("/onboarding/")["Location"] == "/onboarding/resume"
    upload_row = uploaded(signed_in)
    assert signed_in.get("/onboarding/")["Location"] == f"/onboarding/confirm/{upload_row.id}"
    signed_in.post(f"/onboarding/confirm/{upload_row.id}", confirm_data())
    # Set up: sign-in lands on their jobs, not the Evidence page.
    assert signed_in.get("/onboarding/")["Location"] == "/jobs/"
    # With no evidence left, the Evidence page, to add some.
    EvidenceItem.objects.update(archived_at=timezone.now())
    assert signed_in.get("/onboarding/")["Location"] == "/onboarding/done"


# --- Done page: indexing and GitHub ---


def test_done_page_indexes_pending_evidence(signed_in: Client, user: User, ai: Any) -> None:
    upload_row = uploaded(signed_in)
    signed_in.post(f"/onboarding/confirm/{upload_row.id}", confirm_data())

    page = signed_in.get("/onboarding/done").content.decode()
    assert B1 in page
    assert 'hx-trigger="load"' in page  # the page asks for indexing once it loads

    def embed(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"user_id": str(user.pk)}
        count = EvidenceItem.objects.filter(user=user, embedding__isnull=True).update(
            embedding=[0.1] * 768, embedding_model="m1"
        )
        return httpx.Response(200, json={"embedded": count, "model": "m1"})

    ai.post(f"{AI}/v1/embed").mock(side_effect=embed)
    status = signed_in.post("/onboarding/done/index").content.decode()
    assert "Search index ready" in status


def test_indexing_failure_offers_a_retry(signed_in: Client, user: User, ai: Any) -> None:
    EvidenceItem.objects.create(user=user, source="note", source_ref="n", text="t")
    ai.post(f"{AI}/v1/embed").respond(status_code=503)
    status = signed_in.post("/onboarding/done/index").content.decode()
    assert "Try again" in status
    assert 'hx-trigger="load"' not in status  # no automatic retry loop


def _github(mock: Any, body: dict[str, Any]) -> None:
    mock.post(github.GRAPHQL_URL).respond(json=body)


def test_github_import_syncs_evidence(signed_in: Client, user: User, ai: Any) -> None:
    body = json.loads((FIXTURES / "graphql_octocat.json").read_text(encoding="utf-8"))
    _github(ai, body)
    response = signed_in.post("/onboarding/done/github", {"github_username": "octocat"})
    assert response["Location"] == "/onboarding/done"
    repos = EvidenceItem.objects.filter(user=user, source="github_repo", archived_at__isnull=True)
    assert repos.count() == len(body["data"]["user"]["repositories"]["nodes"])
    assert Profile.objects.get(user=user).github_username == "octocat"

    changed = copy.deepcopy(body)
    nodes = changed["data"]["user"]["repositories"]["nodes"]
    nodes[0]["description"] = "Updated description"
    removed = nodes.pop()
    _github(ai, changed)
    signed_in.post("/onboarding/done/github", {"github_username": "octocat"})

    active = EvidenceItem.objects.filter(user=user, source="github_repo", archived_at__isnull=True)
    assert active.count() == len(nodes)
    assert active.filter(text__startswith="Spoon-Knife: Updated description").exists()
    assert not active.filter(url=removed["url"]).exists()
    assert EvidenceItem.objects.filter(user=user, archived_at__isnull=False).count() == 2


def test_github_errors_become_messages(signed_in: Client, ai: Any) -> None:
    body = json.loads((FIXTURES / "graphql_not_found.json").read_text(encoding="utf-8"))
    _github(ai, body)
    response = signed_in.post(
        "/onboarding/done/github", {"github_username": "no-such-user-xyz"}, follow=True
    )
    assert "find the GitHub user" in response.content.decode()


# --- The search command (Block 2 "done when") ---


def test_search_evidence_command(user: User, capsys: pytest.CaptureFixture[str]) -> None:
    hit = {
        "id": "0190f5a2-0000-7000-8000-000000000000",
        "text": B1,
        "source": "resume_bullet",
        "source_ref": "Experience › Northwind Labs › bullet 1",
        "url": "",
        "score": 0.0328,
        "vector_rank": 1,
        "text_rank": 1,
    }
    with respx.mock:
        route = respx.post(f"{AI}/v1/evidence/search").respond(json={"results": [[hit]]})
        call_command("search_evidence", "Django REST APIs", email="ASHA.account@example.com")
    out = capsys.readouterr().out
    assert B1 in out and "vector #1, text #1" in out
    assert json.loads(route.calls.last.request.content)["user_id"] == str(user.pk)

    with pytest.raises(CommandError, match="No user"):
        call_command("search_evidence", "x", email="nobody@example.com")


# --- Schema details ---


def test_evidence_schema_has_generated_tsv_and_the_indexes(user: User) -> None:
    item = EvidenceItem.objects.create(
        user=user, source="note", source_ref="n", text="Built Django REST APIs"
    )
    item.refresh_from_db()
    assert "'django'" in str(item.tsv)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'evidence_items'"
        )
        indexes = dict(cursor.fetchall())
    assert "USING hnsw (embedding vector_cosine_ops)" in indexes["evidence_embedding_hnsw"]
    assert "USING gin (tsv)" in indexes["evidence_tsv_gin"]


def test_an_old_reports_links_come_from_the_resume_it_was_made_with(user: User) -> None:
    """Links are numbered per resume: after a new one, a report from before it showed
    the new resume's second link where the old one's was."""
    now = timezone.now()
    for sha, days, link in (("a", 9, "https://old.example"), ("b", 2, "https://new.example")):
        ResumeUpload.objects.create(
            user=user,
            sha256=sha * 64,
            page_count=1,
            url_map={"[URL_2]": link},
            confirmed_at=now - timedelta(days=days),
        )

    def shown(at: datetime | None) -> str:
        return owner_contact(user, at).urls["[URL_2]"]

    assert shown(now - timedelta(days=5)) == "https://old.example"
    assert shown(now) == shown(None) == "https://new.example"
    # A report older than every resume we still have: the latest is the best guess.
    assert shown(now - timedelta(days=30)) == "https://new.example"
