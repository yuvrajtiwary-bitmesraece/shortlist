# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from shortlist.jobs.forms import JobForm
from shortlist.jobs.models import DESCRIPTION_MAX

LONG_TEXT = "Backend Engineer. Must know Python, Django and PostgreSQL. " * 5


def test_text_or_a_link_is_needed() -> None:
    form = JobForm(data={"text": "", "url": ""})
    assert not form.is_valid()
    assert form.non_field_errors() == ["Paste the job text, or a link to the post."]


def test_pasted_text_must_look_like_a_whole_post() -> None:
    form = JobForm(data={"text": "Python dev"})
    assert not form.is_valid()
    assert "too short" in form.errors["text"][0]


def test_pasted_text_has_a_cap() -> None:
    form = JobForm(data={"text": "x" * (DESCRIPTION_MAX + 1)})
    assert not form.is_valid()
    assert "longer than 12,000" in form.errors["text"][0]


def test_a_browsers_line_endings_dont_count_against_the_cap() -> None:
    post = ("x" * 99 + "\r\n") * (DESCRIPTION_MAX // 100)  # two characters per line break
    form = JobForm(data={"text": post})
    assert form.is_valid(), form.errors
    assert "\r" not in form.cleaned_data["text"]


def test_a_link_without_a_scheme_becomes_https() -> None:
    form = JobForm(data={"url": "jobs.lever.co/acme/123"})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["url"] == "https://jobs.lever.co/acme/123"


def test_pasted_text_is_accepted() -> None:
    form = JobForm(data={"text": LONG_TEXT})
    assert form.is_valid(), form.errors
