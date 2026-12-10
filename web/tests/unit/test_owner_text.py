# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evidence as its owner reads it: real links back in, grouped by entry (ADR 0004)."""

from types import SimpleNamespace

from shortlist.profiles.contact import ContactDetails
from shortlist.profiles.display import group
from shortlist.profiles.templatetags.owner import owner_links, owner_text, site

CONTACT = ContactDetails(
    name="Asha Verma",
    urls={
        "[URL_1]": "https://www.codechef.com/users/asha",
        "[URL_2]": "javascript:alert(1)",
    },
)
PAGE = {"contact": CONTACT}


def test_a_link_shows_as_its_site() -> None:
    assert site("https://www.codechef.com/users/asha") == "codechef.com"
    assert site("https://leetcode.com/u/asha/") == "leetcode.com"


def test_plain_text_puts_the_site_where_the_token_was() -> None:
    line = "CodeChef [URL_1] max rating 2034, by [NAME]."
    assert owner_text(PAGE, line) == "CodeChef codechef.com max rating 2034, by Asha Verma."


def test_a_token_with_no_known_link_is_dropped_not_shown() -> None:
    assert owner_text(PAGE, "Rank 26 [URL_9] in Starters") == "Rank 26 in Starters"
    assert owner_text(PAGE, "Rank 26 [URL_2] in Starters") == "Rank 26 in Starters"


def test_links_open_the_real_address_and_the_rest_is_escaped() -> None:
    html = owner_links(PAGE, "<b>CodeChef</b> [URL_1] & more")
    assert html.startswith("&lt;b&gt;CodeChef&lt;/b&gt; ")
    assert 'href="https://www.codechef.com/users/asha"' in html
    assert 'rel="noopener noreferrer"' in html and ">codechef.com</a>" in html
    assert html.endswith(" &amp; more")
    assert "[URL_1]" not in html


def test_without_contact_details_tokens_still_never_show() -> None:
    """The demo renders the same templates with no `contact` in its context."""
    assert owner_text({}, "Demo at [URL_1]") == "Demo at"
    assert "[URL_1]" not in owner_links({"contact": ""}, "Demo at [URL_1]")


def _item(ref: str) -> SimpleNamespace:
    return SimpleNamespace(source_ref=ref, text=ref)


def test_lines_group_under_their_entry_in_resume_order() -> None:
    groups = group(
        [
            _item("Education › IIT Delhi"),
            _item("Education › DPS Pune"),
            _item("Experience › Acme › bullet 1"),
            _item("Experience › Acme › bullet 2"),
            _item("OPEN SOURCE › 30 merged pull requests › bullet 1"),
            _item("Open Source › Talks"),
            _item("Achievements › 1"),
            _item("Skills › line 1"),
            _item("Skills › line 2"),
        ]
    )
    assert [(g.label, g.title, len(g.items)) for g in groups] == [
        ("", "Education", 2),
        ("Experience", "Acme", 2),
        ("Open Source", "30 merged pull requests", 1),
        ("", "Open Source", 1),
        ("", "Achievements", 1),
        ("", "Skills", 2),
    ]
