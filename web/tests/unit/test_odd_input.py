# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Input that used to end in a 500: digits that aren't 0-9, an over-long GitHub link.
None of these touch the database."""

import pytest
from django.test import RequestFactory

from shortlist.integrations.earlybird import signing
from shortlist.profiles.contact import ContactDetails
from shortlist.profiles.models import Profile
from shortlist.profiles.services import _save_contact
from shortlist.referrers.views import page_of


@pytest.mark.parametrize(("raw", "page"), [("2", 2), ("²", 1), ("٣", 1), ("", 1), ("100", 1)])
def test_a_page_number_is_plain_digits(raw: str, page: int) -> None:
    assert page_of(RequestFactory().post("/", {"page": raw})) == page


def test_a_signature_with_an_odd_timestamp_is_refused_not_a_crash() -> None:
    assert not signing.verify("t=²,v1=abc", b"{}", "a-test-signing-secret", now=0)


def test_a_long_github_link_in_a_resume_is_not_a_username() -> None:
    profile = Profile(links={})
    url = "https://github.com/asha-verma-full-stack-developer-portfolio-2024"
    _save_contact(profile, ContactDetails(github=url, github_username=url.rsplit("/", 1)[1]), "")
    assert profile.github_username == ""  # the column holds 39: saving it was a 500

    _save_contact(profile, ContactDetails(github_username="ashav-test"), "")
    assert profile.github_username == "ashav-test"
