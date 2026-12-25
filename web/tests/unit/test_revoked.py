# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Messages shown after their resume's share link was revoked."""

import pytest

from shortlist.outreach.revoked import without_links

TOKEN = "AbC-123_xyzAbC-123_xyz"
URL = f"https://tryshortlist.vercel.app/r/{TOKEN}"


@pytest.mark.parametrize(
    ("text", "left"),
    [
        (
            f"Hi there,\n\nI've applied.\n\nResume: {URL}\nLinkedIn: x.com · GitHub: y.com\n\nBye",
            "Hi there,\n\nI've applied.\n\nLinkedIn: x.com · GitHub: y.com\n\nBye",
        ),
        (
            f"I'd love to be considered. Resume: {URL}. Thanks!",
            "I'd love to be considered. Thanks!",
        ),
        (f"LinkedIn: x.com · Resume: {URL} · GitHub: y.com", "LinkedIn: x.com · GitHub: y.com"),
        (f"Brief about me : Ex-SDE\n\nMy tailored resume : {URL}", "Brief about me : Ex-SDE"),
        (f"I built Python APIs ({URL}).", "I built Python APIs."),
        (f"Please see my work and resume: {URL}", "Please see my work and"),
    ],
)
def test_the_link_goes_with_its_label(text: str, left: str) -> None:
    assert without_links(text, [TOKEN]) == left


def test_other_links_and_texts_are_left_alone() -> None:
    text = "Resume: https://tryshortlist.vercel.app/r/another-token-still-open\n\n\n\nBye  now"
    assert without_links(text, [TOKEN]) == text
    assert without_links(text, []) == text
