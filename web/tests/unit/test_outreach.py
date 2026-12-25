# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Outreach on the web side (spec 3.8): the template defaults match the AI service's,
placeholder checks, the Gmail link's length rule, the brief's parts, and the forms.
No database."""

import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from shortlist.outreach import brief, gmail, templates
from shortlist.outreach.forms import AnswersForm, MessageSettingsForm
from shortlist.outreach.views import LINKEDIN_NOTE_LIMIT, in_words
from shortlist.profiles.models import ProfileEntry

REPO = Path(__file__).resolve().parents[3]


def test_the_defaults_match_the_ai_services_copy() -> None:
    ai_copy = REPO / "ai" / "shortlist_ai" / "outreach" / "default_templates.json"
    assert templates.defaults() == json.loads(ai_copy.read_text(encoding="utf-8"))
    assert set(templates.defaults()) == set(templates.KINDS)


def test_the_defaults_use_only_allowed_placeholders() -> None:
    for kind, text in templates.defaults().items():
        assert templates.placeholder_errors(kind, text) == []


def test_unknown_placeholders_are_named() -> None:
    (error,) = templates.placeholder_errors("connection_note", "Hi {Name}, {company} {linkedin}")
    assert error.startswith("We don't know {Name}, {linkedin}. You can use: {first_name},")
    assert templates.placeholder_errors("cold_email_body", "{linkedin} {github}") == []
    assert templates.placeholder_errors("followup", "Hi {first_name") == [
        "A { or } is missing its pair."
    ]


def test_only_changed_templates_are_stored() -> None:
    defaults = templates.defaults()
    stored = templates.to_store({**defaults, "followup": "Hi {first_name}, any news?"})
    assert stored == {"followup": "Hi {first_name}, any news?"}
    assert templates.effective(stored)["followup"] == "Hi {first_name}, any news?"
    assert templates.effective(None) == defaults
    assert templates.effective({"connection_note": "  "}) == defaults


def test_a_short_email_opens_in_gmail_whole() -> None:
    url, cut = gmail.fit_gmail("", "Backend Engineer application — Asha", "Hi there,\n\nThanks")
    assert not cut and url.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=&su=")
    query = parse_qs(urlparse(url).query)
    assert query["su"] == ["Backend Engineer application — Asha"]
    assert query["body"] == ["Hi there,\n\nThanks"]


def test_a_long_email_is_cut_to_keep_the_link_under_2000() -> None:
    body = "Hi there,\n\n" + "I built a payments API in Django. " * 80
    url, cut = gmail.fit_gmail("", "Subject", body)
    assert cut and len(url) < 2000
    sent = parse_qs(urlparse(url).query)["body"][0]
    assert sent.endswith("…") and body.startswith(sent[:-1].rstrip())
    # One more word would have gone over.
    longer = " ".join(body.split(" ")[: len(sent[:-1].split(" ")) + 1]) + "…"
    assert len(gmail.gmail_url("", "Subject", longer)) >= 2000


def test_mailto_links_are_encoded() -> None:
    assert gmail.mailto_url("", "A & B", "Line 1\nLine 2") == (
        "mailto:?subject=A%20%26%20B&body=Line%201%0ALine%202"
    )


@pytest.mark.parametrize(
    ("url", "owner"),
    [
        ("https://github.com/nestjs/nest/pull/123", "nestjs"),
        ("https://github.com/apple/swift/pull/9", "apple"),
        ("https://github.com/apple/swift", ""),
        ("https://gitlab.com/apple/swift/pull/9", ""),
        ("", ""),
    ],
)
def test_pr_owners(url: str, owner: str) -> None:
    assert brief._owner(url) == owner


@pytest.mark.parametrize(
    ("end", "part"),
    [
        ("Jun 2025", "Ex-SDE Intern @UKG"),
        ("Present", "SDE Intern @UKG"),
        ("", "SDE Intern @UKG"),
        ("current", "SDE Intern @UKG"),
    ],
)
def test_a_job_reads_ex_once_it_ended(end: str, part: str) -> None:
    entry = ProfileEntry(kind=ProfileEntry.Kind.EXPERIENCE, org="UKG", title="SDE Intern")
    entry.end_date = end
    assert brief._job_part(entry) == part


@pytest.mark.parametrize(
    ("end", "ended"),
    [
        ("Dec 2026", False),  # this month
        ("January 2027", False),
        ("Jan. 2027", False),
        ("06/2027", False),
        ("2027-06", False),
        ("2027", False),
        ("Jun '27", False),  # the year in two digits read as ended: "Ex-SDE Intern"
        ("Jun\u201927", False),
        ("Jun 27", False),
        ("06/27", False),
        ("Dec '26", False),
        ("Nov '26", True),
        ("11/26", True),
        ("Aug 25", True),
        ("Nov 2026", True),
        ("11/2026", True),
        ("2026", True),
        ("Summer", True),
    ],
)
def test_an_internship_with_a_later_end_date_hasnt_ended(end: str, ended: bool) -> None:
    assert brief._ended(end, date(2026, 12, 19)) is ended


def test_shortening_steps_read_as_a_sentence() -> None:
    assert in_words([]) == ""
    assert in_words(["left out the location"]) == "left out the location"
    assert in_words(["left out the location", "shortened your brief", "left out the role"]) == (
        "left out the location, shortened your brief and left out the role"
    )


def test_the_linkedin_warning_is_the_specs() -> None:
    assert LINKEDIN_NOTE_LIMIT.startswith("Free LinkedIn allows only 5 notes a month.")


def _settings(**overrides: str) -> dict[str, str]:
    data = {"brief_line": "SDE Intern @UKG", **templates.defaults()}
    data.update(overrides)
    return data


def test_settings_form_accepts_the_defaults_and_fills_blanks() -> None:
    form = MessageSettingsForm(data=_settings(followup="  ", linkedin_premium="on"))
    assert form.is_valid(), form.errors
    assert form.cleaned_data["followup"] == templates.defaults()["followup"]
    assert form.cleaned_data["linkedin_premium"] is True


def test_settings_form_refuses_unknown_placeholders() -> None:
    form = MessageSettingsForm(data=_settings(connection_note="Hi {first_name} at {compnay}"))
    assert not form.is_valid()
    assert "We don't know {compnay}." in form.errors["connection_note"][0]


def test_a_browsers_line_endings_dont_count_in_a_template() -> None:
    body = ("y" * 99 + "\r\n") * 19 + "z" * 99  # 1,999 characters as typed
    form = MessageSettingsForm(data=_settings(followup=body))
    assert form.is_valid(), form.errors
    assert "\r" not in form.cleaned_data["followup"]


def test_settings_form_limits_lengths() -> None:
    form = MessageSettingsForm(data=_settings(brief_line="x" * 201, cold_email_subject="y" * 201))
    assert not form.is_valid()
    assert set(form.errors) == {"brief_line", "cold_email_subject"}


def test_answers_form_takes_one_question_per_line() -> None:
    form = AnswersForm(data={"questions": "  Why   this role?\n\nDescribe an API you built.\n"})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["questions"] == ["Why this role?", "Describe an API you built."]


def test_a_limit_on_its_own_line_belongs_to_the_question_above() -> None:
    pasted = (
        "Why this role? *\n0/300\nDescribe an API you built.\n(Max 150 words)\nOptional\n"
        "Character limit: 500\nWhat words describe you?\nIn 100 words or less, who are you?"
    )
    form = AnswersForm(data={"questions": pasted})
    assert form.is_valid()
    assert form.cleaned_data["questions"] == [
        "Why this role? * 0/300",
        "Describe an API you built. (Max 150 words) Optional Character limit: 500",
        "What words describe you?",
        "In 100 words or less, who are you?",
    ]
    assert not AnswersForm(data={"questions": "0/300\n(150 words)"}).is_valid()  # no question


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("\n  \n", "This field is required."),
        ("\n".join(f"Q{n}?" for n in range(6)), "at most 5 questions"),
        ("x" * 501, "at most 500 characters"),
    ],
)
def test_answers_form_refuses_too_many_or_too_long(text: str, error: str) -> None:
    form = AnswersForm(data={"questions": text})
    assert not form.is_valid()
    assert error in form.errors["questions"][0]
