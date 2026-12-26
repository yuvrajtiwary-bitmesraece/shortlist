# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Contact-detail splitting (spec 3.4, 9): synthetic resumes, a table of cases."""

import time

import pytest

from shortlist.profiles.contact import (
    EMAIL_TOKEN,
    NAME_TOKEN,
    PHONE_TOKEN,
    ContactDetails,
    mask_known,
    mask_private,
    normalize,
    place_links,
    split_contact,
    unmask,
)

HEADER = "ASHA VERMA\n{contact}\nEXPERIENCE\n- Built things\n"


def masked(contact_line: str) -> str:
    return split_contact(HEADER.format(contact=contact_line)).text.splitlines()[1]


@pytest.mark.parametrize(
    "phone",
    [
        "+91 98765 43210",
        "+91-98765-43210",
        "+919876543210",
        "(+91) 98765-43210",
        "098765 43210",
        "9876543210",
        "98765 43210",
        "91 98765 43210",
        "080-2345 6789",  # Bengaluru landline
        "+1 (415) 555-0132",
        "(415) 555-0132",
        "+44 20 7946 0958",
        "+65 6123 4567",
        "98765.43210",
        "987.654.3210",
        "98 76 54 32 10",
        "9 8 7 6 5 4 3 2 1 0",  # letter-spaced headers
    ],
)
def test_phone_numbers_are_masked(phone: str) -> None:
    result = split_contact(HEADER.format(contact=f"Pune | {phone} | Open to relocate"))
    assert result.text.splitlines()[1] == f"Pune | {PHONE_TOKEN} | Open to relocate"
    assert result.contact.phones == [" ".join(phone.split())]


@pytest.mark.parametrize(
    "text",
    [
        "Jan 2021 - Mar 2023",
        "2019 - 2023",
        "01.06.2021 - 30.09.2021",
        "06/2021 - 09/2023",
        "CGPA 8.52/10",
        "served 1,200,000 requests",
        "cut latency by 40% across 3 regions",
        "Python 3.10.12 and Node 20.11.1",
        "192.168.1.1",
        "Rank 1234 of 56789 in JEE",
        "ISBN 978-3-16-148410-0",
        # Ten digits starting with 6 to 9, like an Indian mobile, but a grade and years.
        "B.Tech, CGPA: 8.5 2019 - 2023",
        "8.1 2021-2025",
        "CGPA 9.1\n2020 - 2024",
        "SGPA 8.9 8.7 9.1 9.0 8.8",
        "Ranks 7 8 2021 2022",
    ],
)
def test_numbers_that_are_not_phones_stay(text: str) -> None:
    body = f"[NAME]\nEXPERIENCE\n- {text}"
    assert split_contact(body).text == body


def test_a_grade_and_its_years_never_turn_into_the_phone_number() -> None:
    text = "Asha Verma\n+91 98765 43210\nEDUCATION\nCGPA: 8.5 2019 - 2023"
    result = split_contact(text)
    assert result.contact.phones == ["+91 98765 43210"]
    assert unmask(result.text, result.contact) == text


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("98765 43210 91234 56780", f"{PHONE_TOKEN} {PHONE_TOKEN}"),
        ("98765 43210 - 91234 56780", f"{PHONE_TOKEN} - {PHONE_TOKEN}"),
        ("9876543210 9123456780", f"{PHONE_TOKEN} {PHONE_TOKEN}"),
        ("CGPA 8.5 2019 - 2023 98765 43210", f"CGPA 8.5 2019 - 2023 {PHONE_TOKEN}"),
    ],
)
def test_a_phone_behind_other_numbers_is_masked_too(line: str, expected: str) -> None:
    result = split_contact(f"ASHA VERMA\n{line}\n")
    assert result.text.splitlines()[1] == expected


def test_a_phone_glued_to_a_year_is_still_found() -> None:
    result = split_contact("ASHA VERMA\nPhone 98765 43210 2023 graduate\n")
    assert result.text.splitlines()[1] == f"Phone {PHONE_TOKEN} 2023 graduate"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("asha.verma@example.com", EMAIL_TOKEN),
        ("mailto:asha+jobs@mail.example.co.in", EMAIL_TOKEN),
        ("Email: ASHA@EXAMPLE.COM.", f"Email: {EMAIL_TOKEN}."),
    ],
)
def test_emails_are_masked_and_lowercased(line: str, expected: str) -> None:
    result = split_contact(HEADER.format(contact=line))
    assert result.text.splitlines()[1] == expected
    assert result.contact.email == result.contact.email.lower()


@pytest.mark.parametrize(
    ("line", "masked_line", "url"),
    [
        ("https://example.dev/work", "[URL_1]", "https://example.dev/work"),
        ("www.example.org/me.", "[URL_1].", "https://www.example.org/me"),
        ("linkedin.com/in/asha-v", "[URL_1]", "https://linkedin.com/in/asha-v"),
        ("ashav.github.io", "[URL_1]", "https://ashav.github.io"),
        ("(github.com/ashav)", "([URL_1])", "https://github.com/ashav"),
        ("ashaverma.dev | Pune", "[URL_1] | Pune", "https://ashaverma.dev"),  # header only
    ],
)
def test_links_become_numbered_tokens(line: str, masked_line: str, url: str) -> None:
    result = split_contact(HEADER.format(contact=line))
    assert result.text.splitlines()[1] == masked_line
    assert result.contact.urls == {"[URL_1]": url}


def test_library_names_in_the_body_are_not_links() -> None:
    body = "[NAME]\nEXPERIENCE\n- Built chat with socket.io, Next.js and Chart.js"
    assert split_contact(body).text == body


def test_the_same_link_twice_shares_one_token() -> None:
    text = "ASHA VERMA\ngithub.com/ashav\nPROJECTS\n- Code at https://github.com/ashav/\n"
    result = split_contact(text)
    assert result.text.count("[URL_1]") == 2
    assert list(result.contact.urls) == ["[URL_1]"]


@pytest.mark.parametrize(
    ("first_line", "name"),
    [
        ("ASHA VERMA", "Asha Verma"),
        ("Asha Verma", "Asha Verma"),
        ("Asha Verma | Backend Developer", "Asha Verma"),
        ("A. P. J. Kalam", "A. P. J. Kalam"),
        ("Mary-Jane O'Neil", "Mary-Jane O'Neil"),
        ("José Núñez", "José Núñez"),
        ("Łukasz Nowak", "Łukasz Nowak"),
        ("Asha de Souza", "Asha de Souza"),
        ("asha verma", "asha verma"),
        ("Sai Venkata Naga Lakshmi Narasimha Rao", "Sai Venkata Naga Lakshmi Narasimha Rao"),
        ("Asha Verma Backend Developer", "Asha Verma"),
        ("ASHA VERMA 📍 Pune", "Asha Verma"),
        ("Asha Verma Pune, India", "Asha Verma"),
        ("Asha Verma B.Tech, IIT Delhi", "Asha Verma"),
    ],
)
def test_name_is_found_in_the_first_lines_and_masked_everywhere(first_line: str, name: str) -> None:
    text = f"{first_line}\nPune\nSUMMARY\n- {name} builds backends.\n"
    result = split_contact(text)
    assert result.contact.name == name
    assert result.text.splitlines()[0].startswith(NAME_TOKEN)
    assert result.text.splitlines()[3] == f"- {NAME_TOKEN} builds backends."


@pytest.mark.parametrize(
    "top",
    [
        "Asha Verma (She/Her)",
        "Asha Verma's Resume",
        "Resume - Asha Verma",
        "Name: Asha Verma",
        "ASHA\nVERMA",
        "A S H A  V E R M A",
        "Machine Learning\nAsha Verma",
        "Open Source Contributor\nAsha Verma",
    ],
)
def test_the_name_is_hidden_however_the_top_is_laid_out(top: str) -> None:
    result = split_contact(f"{top}\n+91 98765 43210\nSUMMARY\n- Asha Verma builds backends.\n")
    assert result.contact.name == "Asha Verma"
    assert "asha" not in result.text.lower() and "A S H A" not in result.text
    assert result.text.endswith(f"- {NAME_TOKEN} builds backends.")


def test_a_one_word_name_needs_the_contact_line_under_it() -> None:
    assert split_contact("Karthikeyan\n+91 98765 43210\nSKILLS").contact.name == "Karthikeyan"
    assert split_contact("Highlights\nBuilt things\nSKILLS").contact.name == ""


@pytest.mark.parametrize(
    ("top", "account", "name"),
    [
        # What the header alone can't settle, the name on the account does.
        ("Data Science Enthusiast | Asha Verma", "Asha Verma", "Asha Verma"),
        ("Building things that last\nAsha K. Verma", "ASHA VERMA", "Asha K. Verma"),
        ("Hello, I'm Jose Nunez", "José Núñez", "Jose Nunez"),
        ("ASHA\nVERMA", "BTECH10422 ASHA VERMA", "Asha Verma"),
        # It never cuts a longer name short, and a stranger's account changes nothing.
        ("Asha Verma Rao", "Asha Verma", "Asha Verma Rao"),
        ("Asha Verma", "Rahul Mehta", "Asha Verma"),
        ("Asha Verma", "Asha", "Asha Verma"),
    ],
)
def test_the_account_name_helps(top: str, account: str, name: str) -> None:
    result = split_contact(f"{top}\nasha@example.com\nSKILLS\nPython", None, account)
    assert result.contact.name == name
    assert "Verma" not in result.text and "Nunez" not in result.text


SIDEBAR = "Contact\n+91 98765 43210\n{email}\nSkills\nPython, Django\n"
BODY = "Backend Developer\nExperience\nAcme Payments\nBuilt REST APIs\nRain Radar\n"


@pytest.mark.parametrize(
    ("top", "big", "email", "account"),
    [
        # The biggest words on the page, though the sidebar's text comes first.
        ("Asha Verma", [["Asha Verma"], ["Contact", "Skills"]], "av01@example.com", ""),
        ("ASHA\nVERMA", [["ASHA", "VERMA"]], "av01@example.com", ""),
        ("A S H A  V E R M A", [["A S H A  V E R M A"]], "av01@example.com", ""),
        ("Asha Verma", [["Contact", "Asha Verma", "Skills"]], "av01@example.com", ""),
        # Several names of one size: the one their email is made of.
        ("Asha Verma", [["Acme Payments", "Asha Verma"]], "asha.verma@example.com", ""),
        ("Asha", [["Asha"]], "asha@example.com", ""),
        # Nothing is big: their email, or the name on their account.
        ("Asha Verma", [], "asha.verma@example.com", ""),
        ("Asha K. Verma", [], "av01@example.com", "Asha Verma"),
    ],
)
def test_a_name_beside_a_sidebar_is_hidden(
    top: str, big: list[list[str]], email: str, account: str
) -> None:
    text = f"{SIDEBAR.format(email=email)}{top}\n{BODY}"
    result = split_contact(text, None, account, big)
    assert result.contact.name.split()[0] == "Asha"
    assert not any(word in result.text.casefold() for word in ("asha", "verma", "a s h a"))
    assert "Acme Payments" in result.text


@pytest.mark.parametrize(
    "big", [[["Acme Payments", "Rain Radar"]], [["Core Strengths"]], [["Backend Developer"]]]
)
def test_other_big_words_dont_replace_the_name_at_the_top(big: list[list[str]]) -> None:
    text = f"Asha Verma\nav01@example.com\nCore Strengths\nPython\n{BODY}"
    result = split_contact(text, None, "", big)
    assert result.contact.name == "Asha Verma"
    assert "Asha" not in result.text


@pytest.mark.parametrize(
    ("line", "masked", "url"),
    [
        (
            "LeetCode: asha_verma9 (Knight)",
            "LeetCode: [URL_1] (Knight)",
            "leetcode.com/u/asha_verma9",
        ),
        ("GitHub - ashav12.", "GitHub - [URL_1].", "github.com/ashav12"),
        ("GitHub profile: @asha-verma", "GitHub profile: [URL_1]", "github.com/asha-verma"),
        ("LinkedIn asha-verma-1a2b", "LinkedIn [URL_1]", "linkedin.com/in/asha-verma-1a2b"),
        ("Live at radar.ashaverma.dev", "Live at [URL_1]", "radar.ashaverma.dev"),
        ("instagram.com/asha.verma", "[URL_1]", "instagram.com/asha.verma"),
        # A link that sat on the site's name or on the username isn't repeated.
        ("Kaggle: ashaverma https://kaggle.com/av", "Kaggle: [URL_1]", "kaggle.com/av"),
        ("Kaggle https://kaggle.com/av : ashaverma", "Kaggle [URL_1]", "kaggle.com/av"),
    ],
)
def test_a_username_made_of_the_name_is_a_link(line: str, masked: str, url: str) -> None:
    text = f"Asha Verma\nav01@example.com\nSkills\nPython\nExperience\nAcme\nTeam lead\n{line}"
    result = split_contact(text)
    assert result.text.splitlines()[-1] == masked
    assert result.contact.urls == {"[URL_1]": f"https://{url}"}


def test_the_persons_own_site_is_the_portfolio_and_a_project_on_it_is_not() -> None:
    top = "Asha Verma\nav01@example.com\nSkills\nPython\nExperience\nAcme\nTeam lead\n"
    result = split_contact(f"{top}Live at radar.ashaverma.dev\nashaverma.dev\nGitHub: ashav")
    assert result.contact.portfolio == "https://ashaverma.dev"
    assert result.contact.github_username == "ashav"


@pytest.mark.parametrize(
    "line",
    ["GitHub Actions, GitLab CI", "GitHub: Asha's bot", "HackerRank 5 star", "Node.js, ASP.NET"],
)
def test_other_words_after_a_site_stay(line: str) -> None:
    text = f"Asha Verma\nav01@example.com\nSkills\nPython\nExperience\nAcme\nTeam lead\n{line}"
    result = split_contact(text)
    assert result.text.splitlines()[-1] == line
    assert result.contact.urls == {}


def test_a_company_above_the_name_is_not_the_name() -> None:
    text = f"Acme Payments\nBuilt REST APIs\nAsha Verma\nav01@example.com\n{BODY}"
    result = split_contact(text, None, "", [["Asha Verma"]])
    assert result.contact.name == "Asha Verma"
    assert "Acme Payments" in result.text and "Asha" not in result.text


@pytest.mark.parametrize(
    "first_line",
    [
        "RESUME",
        "Curriculum Vitae",
        "Software Engineer",
        "Pune",
        "Results-driven problem solver",
        "Backend and data engineer",
    ],
)
def test_headings_are_not_names(first_line: str) -> None:
    assert split_contact(f"{first_line}\nEXPERIENCE\n").contact.name == ""


def test_powers_and_trademarks_survive() -> None:
    text = "- Sorted 10⁶ rows in O(n²) on AWS™ and Office™ 365"
    assert normalize(text) == "- Sorted 10^6 rows in O(n^2) on AWS and Office 365"


def test_hidden_pdf_links_are_recorded_and_classified() -> None:
    text = "ASHA VERMA\nLinkedIn | GitHub | Portfolio | Email\nEXPERIENCE\n- Built things"
    result = split_contact(
        text,
        [
            "https://www.linkedin.com/in/asha-verma/",
            "https://github.com/ashav",
            "https://ashaverma.dev/",
            "mailto:asha@example.com",
            "tel:+919876543210",
        ],
    )
    assert result.text == text.replace("ASHA VERMA", NAME_TOKEN)  # links were hidden
    contact = result.contact
    assert contact.linkedin == "https://www.linkedin.com/in/asha-verma/"
    assert contact.github == "https://github.com/ashav"
    assert contact.github_username == "ashav"
    assert contact.portfolio == "https://ashaverma.dev/"
    assert contact.email == "asha@example.com"
    assert contact.phone == "+919876543210"


def test_only_linkedin_itself_counts_as_the_linkedin_profile() -> None:
    text = "ASHA VERMA\nLinkedIn | Profile\nEXPERIENCE\n- Built things"
    # The look-alike comes first, so a suffix match would have taken it.
    result = split_contact(
        text, ["https://notlinkedin.com/in/asha", "https://in.linkedin.com/in/asha-verma"]
    )
    assert result.contact.linkedin == "https://in.linkedin.com/in/asha-verma"


def test_a_hidden_personal_site_written_in_the_body_is_masked() -> None:
    text = "ASHA VERMA\nPortfolio\nPROJECTS\n- Blog at ashaverma.dev/blog.\n"
    result = split_contact(text, ["https://ashaverma.dev/"])
    assert result.text.splitlines()[3] == "- Blog at [URL_2]."
    assert result.contact.urls["[URL_2]"] == "https://ashaverma.dev/blog"


def test_project_demo_links_are_not_the_portfolio() -> None:
    text = "ASHA VERMA\nPune | linkedin.com/in/asha\nPROJECTS\n- Live: https://demo.vercel.app/x\n"
    assert split_contact(text).contact.portfolio == ""


def test_the_ai_never_sees_any_contact_detail() -> None:
    text = (
        "Asha Verma\n+91 98765 43210 | asha@example.com | linkedin.com/in/asha | ashaverma.dev\n"
        "EXPERIENCE\n- Asha Verma led the API work; reach her at asha@example.com\n"
    )
    out = split_contact(text).text
    for secret in ("Asha", "Verma", "98765", "asha@", "linkedin.com", "ashaverma.dev"):
        assert secret not in out


def test_unmask_puts_values_back_for_the_owner() -> None:
    result = split_contact("ASHA VERMA\nasha@example.com | github.com/ashav\nSKILLS\n")
    assert unmask(result.text, result.contact).splitlines()[:2] == [
        "Asha Verma",
        "asha@example.com | https://github.com/ashav",
    ]


def test_mask_known_reuses_tokens_and_adds_new_links() -> None:
    contact = ContactDetails(
        name="Asha Verma",
        emails=["asha@example.com"],
        urls={"[URL_1]": "https://github.com/ashav"},
    )
    out = mask_known(
        "Asha Verma: github.com/ashav, https://new.example/x, a@b.io, 98765 43210", contact
    )
    assert out == f"{NAME_TOKEN}: [URL_1], [URL_2], {EMAIL_TOKEN}, {PHONE_TOKEN}"
    assert contact.urls["[URL_2]"] == "https://new.example/x"


def test_mask_known_hides_a_username_typed_on_the_confirm_screen() -> None:
    contact = ContactDetails(
        name="Asha Verma", urls={"[URL_1]": "https://leetcode.com/u/ashaverma"}
    )
    text = mask_known("LeetCode: ashaverma, GitHub: ashaverma", contact)
    assert text == "LeetCode: [URL_1], GitHub: [URL_2]"
    assert contact.urls["[URL_2]"] == "https://github.com/ashaverma"


def test_mask_private_keeps_project_links() -> None:
    assert (
        mask_private("Demo at https://x.vercel.app, mail me@x.io or +91 98765 43210")
        == f"Demo at https://x.vercel.app, mail {EMAIL_TOKEN} or {PHONE_TOKEN}"
    )


@pytest.mark.parametrize("unit", ["a.", "a-", "asha verma ", "a@", "github: aaaa", "Asha\n", " "])
def test_a_long_run_is_read_quickly(unit: str) -> None:
    """Each of these took minutes: a pattern read the run again from each of its letters."""
    text = f"Asha Verma | x{unit * (40_000 // len(unit))}y\nasha@example.com"
    started = time.process_time()
    split_contact(text, [], "Asha Verma")
    assert time.process_time() - started < 5


def test_normalize_fixes_pdf_ligatures_and_soft_hyphens() -> None:
    assert normalize("eﬃcient ﬁx­ es  \nnext") == "efficient fix es\nnext"


def test_hidden_links_are_written_after_their_words_below_the_header() -> None:
    from shortlist.profiles import pdf
    from tests.pdfs import LINKED_RESUME, make_linked_pdf

    parsed = pdf.extract_text(make_linked_pdf(LINKED_RESUME))
    masked = split_contact(place_links(parsed.text, parsed.anchors), parsed.links)
    lines = masked.text.splitlines()
    mock = next(line for line in lines if line.startswith("Mock Interviewer"))
    pixel = next(line for line in lines if line.startswith("Pixel Studio"))
    tokens = {url: token for token, url in masked.contact.urls.items()}
    github, live = (
        tokens["https://github.com/ashav-test/mock"],
        tokens["https://mock-demo.example.com"],
    )
    assert " ".join(mock.split()) == f"Mock Interviewer | Next.js | GitHub {github} | Live {live}"
    colab = tokens["https://colab.research.google.com/drive/x1"]
    assert " ".join(pixel.split()).startswith(f"Pixel Studio | PyTorch | Colab {colab} | [URL_")
    # The header keeps its links hidden: the name and contact line are read as before.
    assert lines[0] == NAME_TOKEN
    assert "LinkedIn" in lines[1] and "linkedin.com" not in lines[1]
    assert masked.contact.linkedin == "https://www.linkedin.com/in/asha-test"


def test_a_link_already_written_out_is_not_added_again() -> None:
    text = "\n".join(
        ["ASHA VERMA", "Pune", "PROJECTS", "Pixel | code: github.com/ashav-test/pixel"]
    )
    offset = len(text)
    assert place_links(text, [(offset, "https://github.com/ashav-test/pixel")]) == text
    assert place_links(text, [(offset, "mailto:asha@example.com")]) == text


def test_a_degree_at_the_top_is_not_a_website() -> None:
    # "B.Tech" looked like a domain: it became the portfolio link, https://B.Tech, and
    # the AI read [URL_1] in place of the degree.
    top = (
        "Asha Verma\nB.Tech CSE, IIT Delhi | M.Com | ASP.NET Developer\nashaverma.dev\nSKILLS\nJava"
    )
    found = split_contact(top)
    assert "B.Tech CSE, IIT Delhi | M.Com | ASP.NET Developer" in found.text
    assert found.contact.urls == {"[URL_1]": "https://ashaverma.dev"}
    assert found.contact.portfolio == "https://ashaverma.dev"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("9876543210/8765432109", "[PHONE]/[PHONE]"),
        ("Mob.9876543210", "Mob.[PHONE]"),
        ("Ph.No.9876543210", "Ph.No.[PHONE]"),
        ("98765\u201343210", "[PHONE]"),
        ("+91\u201398765\u201343210", "[PHONE]"),
        ("Built 10/2019 \u2013 12/2023", "Built 10/2019 \u2013 12/2023"),
        ("docs/9876543210", "docs/9876543210"),
    ],
)
def test_the_ways_indian_resumes_write_phone_numbers(line: str, expected: str) -> None:
    assert masked(line) == expected


@pytest.mark.parametrize(
    ("name", "elsewhere"),
    [
        ("Rahul D\u2019Souza", "Rahul D'Souza"),
        ("Karthik S.", "Karthik S"),
        ("K. Srinivasan", "K Srinivasan"),
    ],
)
def test_names_with_initials_and_curly_quotes_are_masked(name: str, elsewhere: str) -> None:
    found = split_contact(f"{name}\nx@example.com\nPROJECTS\nMade by {elsewhere}, alone.\n")
    assert found.contact.name == name
    assert found.text == "[NAME]\n[EMAIL]\nPROJECTS\nMade by [NAME], alone."


@pytest.mark.parametrize("unseen", ["\u200b", "\u200d", "\u2060", "\ufeff", "\u200e"])
def test_unseen_characters_hide_nothing_from_the_masking(unseen: str) -> None:
    # Google Docs and Canva leave them in the PDF. The phone number and the name went to
    # the AI unmasked, and the saved link had one at its end.
    masked = split_contact(
        f"{unseen}Asha Verma\n+91{unseen}98765{unseen}43210\nlinkedin.com/in/asha{unseen} | Pune\n"
        "Experience\nBuilt REST APIs"
    )
    assert masked.text.startswith("[NAME]\n[PHONE]\n[URL_1] | Pune")
    assert masked.contact.name == "Asha Verma"
    assert masked.contact.phones == ["+919876543210"]
    assert masked.contact.linkedin == "https://linkedin.com/in/asha"


def test_a_typographic_hyphen_keeps_the_email_and_the_links_whole() -> None:
    masked = split_contact(
        "Asha Verma\nasha\u2010v@example.com | github.com/asha\u2011v\nExperience\nBuilt APIs"
    )
    assert masked.contact.emails == ["asha-v@example.com"]  # "asha" was left in the text
    assert masked.contact.github == "https://github.com/asha-v"
    assert "asha" not in masked.text
