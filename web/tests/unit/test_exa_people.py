# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Reading people out of Exa's people search (delta 2026-12-08): who works at the
company now, colleges and companies matched without guessing, and the cascade's order.
All names and companies here are made up."""

from datetime import date
from typing import Any

import pytest

from shortlist.referrers import people, roles
from shortlist.referrers import query as q

COMPANY = people.Company.of("Northwind Labs Pvt. Ltd.", "northwindlabs.com")
TODAY = date(2026, 12, 8)
BACKEND = roles.for_category("backend")
TARGET = q.Target(domain="northwindlabs.com", today=TODAY, role=BACKEND, city="bengaluru")
COLLEGE = people.College.of("BIT Mesra", "")


def result(
    name: str = "Asha Verma",
    title: str = "Software Engineer II",
    *,
    company: str = "Northwind Labs",
    start: str | None = "2021-03",
    end: str | None = None,
    schools: tuple[str, ...] = (),
    location: Any = "Bengaluru, Karnataka, India",
    past: tuple[str, ...] = (),
    url: str = "https://www.linkedin.com/in/asha-verma-fixture",
    ident: str = "person-1",
    highlights: list[str] | None = None,
) -> dict[str, Any]:
    dates = {"from": start, "to": end} if start or end else None
    work: list[dict[str, Any]] = [{"title": title, "company": {"id": "c", "name": company}}]
    if dates:
        work[0]["dates"] = dates
    for org in past:
        work.append(
            {
                "title": "Intern",
                "company": {"name": org},
                "dates": {"from": "2019-01", "to": "2019-06"},
            }
        )
    return {
        "id": "r",
        "url": url,
        "title": f"{name} - {title} - {company} | LinkedIn",
        "highlights": highlights or [],
        "entities": [
            {
                "id": ident,
                "type": "person",
                "version": 1,
                "properties": {
                    "name": name,
                    "location": location,
                    "workHistory": work,
                    "educationHistory": [{"institution": {"name": s}} for s in schools],
                },
            }
        ],
    }


# --- Colleges ---


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("BIT Mesra", "Birla Institute of Technology, Mesra"),
        ("BIT Mesra", "Birla Institute of Technology, Mesra, Ranchi"),
        ("IIT Delhi", "Indian Institute of Technology Delhi"),
        ("IIT Bombay, Powai", "Indian Institute of Technology (IIT), Bombay"),
        ("Birla Institute of Technology", "BIRLA INSTITUTE OF TECHNOLOGY"),
    ],
)
def test_the_same_college_written_differently(a: str, b: str) -> None:
    assert people.same_school(a, b) and people.same_school(b, a)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("BIT Mesra", "Birla Institute of Technology and Science, Pilani"),
        ("Birla Institute of Technology", "Birla Institute of Technology and Science"),
        ("Delhi University", "Delhi Technological University"),
        ("IIT Delhi", "IIT Bombay"),
        ("BIT Mesra", "BIT"),
        ("", "Birla Institute of Technology"),
    ],
)
def test_different_colleges_never_match(a: str, b: str) -> None:
    assert not people.same_school(a, b) and not people.same_school(b, a)


def test_a_profile_passage_can_show_the_college() -> None:
    college = people.College.of("Birla Institute of Technology, Mesra")
    said = people.parse(result(highlights=["B.Tech, studied at BIT Mesra (2016–2020)"]), COMPANY)
    silent = people.parse(result(highlights=["Builds payment APIs in Go"]), COMPANY)
    assert said and college.includes(said)
    assert silent and not college.includes(silent)
    # Initials of two words are too loose to count ("bi technology").
    assert ("bi", "technology") not in college.phrases


# --- Companies ---


def test_a_company_matches_by_name_or_website_name() -> None:
    assert COMPANY.matches("Northwind Labs")
    assert COMPANY.matches("NORTHWIND LABS PRIVATE LIMITED")
    assert COMPANY.matches("Northwind")
    assert people.Company.of("Contoso", "contoso.com").matches("Contoso Cloud Services")
    assert not COMPANY.matches("Northwinds")
    assert not COMPANY.matches("Southwind Labs")
    assert not COMPANY.matches("")


def test_a_company_named_by_its_website_matches_profiles_that_use_its_name() -> None:
    """A job at "Parsewave.ai" found nobody whose profile said "Parsewave", unless an
    email look-up had found the company's site first (delta 2026-12-09)."""
    named = people.Company.of("Parsewave.ai")
    for theirs in ("Parsewave", "Parsewave Inc.", "Parsewave AI", "parsewave.ai"):
        assert named.matches(theirs), theirs
    assert not named.matches("Paramount")
    assert people.Company.of("CodeRabbit AI").matches("CodeRabbit")
    assert people.Company.of("Zepto.co.in").matches("Zepto")
    # Other names match word for word only: "Scale AI" isn't Scale Venture Partners.
    assert not people.Company.of("Scale AI").matches("Scale Venture Partners")
    # Too short to be a name on its own: "X.ai" isn't X.
    assert not people.Company.of("X.ai").matches("X")
    # Not web endings: "Node.js" stays "Node.js".
    assert people.company_aliases("Node.js Foundation") == ()
    assert people.company_aliases("Razorpay Software Pvt. Ltd.") == ()


@pytest.mark.parametrize(
    ("name", "search", "host"),
    [
        ("Parsewave.ai", "Parsewave", "parsewave.ai"),
        ("Cal.com", "Cal", "cal.com"),
        ("Zepto.co.in", "Zepto", "zepto.co.in"),
        ("X.ai", "X.ai", "x.ai"),
        ("CodeRabbit AI", "CodeRabbit AI", ""),
        ("Amazon.com, Inc.", "Amazon.com, Inc.", ""),
        ("Node.js Foundation", "Node.js Foundation", ""),
    ],
)
def test_a_name_that_is_a_web_address_is_searched_by_its_name(
    name: str, search: str, host: str
) -> None:
    assert people.search_name(name) == search
    assert people.host_name(name) == host


# --- One result ---


def test_someone_working_there_now_is_read_from_their_history() -> None:
    person = people.parse(
        result(schools=("Birla Institute of Technology, Mesra",), past=("Contoso Analytics",)),
        COMPANY,
    )
    assert person is not None
    assert (person.id, person.name, person.title) == (
        "person-1",
        "Asha Verma",
        "Software Engineer II",
    )
    assert person.start == date(2021, 3, 1)
    assert person.schools == ("Birla Institute of Technology, Mesra",)
    assert person.past_companies == ("Contoso Analytics",)
    assert person.url == "https://www.linkedin.com/in/asha-verma-fixture"


def test_someone_who_left_or_works_elsewhere_is_dropped() -> None:
    assert people.parse(result(end="2024-05"), COMPANY) is None
    assert people.parse(result(company="Contoso Analytics"), COMPANY) is None


def test_a_role_without_dates_counts_only_if_it_is_the_latest() -> None:
    latest = result(start=None)
    older = result(start=None)
    older["entities"][0]["properties"]["workHistory"].insert(
        0, {"title": "SDE", "company": {"name": "Contoso"}, "dates": {"from": "2025-01"}}
    )
    assert people.parse(latest, COMPANY) is not None
    assert people.parse(older, COMPANY) is None


def test_iso_dates_are_read() -> None:
    person = people.parse(result(start="2022-07-01T00:00:00.000Z"), COMPANY)
    assert person and person.start == date(2022, 7, 1)


def test_without_a_history_the_title_line_must_end_with_the_company() -> None:
    bare = {"url": "https://www.linkedin.com/in/rohan-fixture", "title": ""}
    cases = {
        "Rohan Mehta - Backend Engineer - Northwind Labs | LinkedIn": (
            "Rohan Mehta",
            "Backend Engineer",
        ),
        "Rohan Mehta - SDE 2 at Northwind Labs | LinkedIn": ("Rohan Mehta", "SDE 2"),
        "Rohan Mehta – Northwind Labs | LinkedIn": ("Rohan Mehta", ""),
        "Rohan Mehta - Ex-Northwind Labs - Contoso | LinkedIn": None,
        "Rohan Mehta - Backend Engineer at Contoso": None,
        "Northwind Labs": None,
    }
    for line, expected in cases.items():
        person = people.parse({**bare, "title": line}, COMPANY)
        assert (person and (person.name, person.title)) == (expected or None), line
    found = people.parse(
        {**bare, "title": "Rohan Mehta - SDE - Northwind Labs | LinkedIn"}, COMPANY
    )
    assert found and found.id.startswith("u:") and len(found.id) <= 100


def test_names_that_arent_names_are_refused() -> None:
    assert people.clean_name("asha verma") == "Asha Verma"
    assert people.clean_name("https://example.com/asha") == ""
    assert people.clean_name("A") == ""
    assert people.clean_name("Priya Sharma (She/Her)") == "Priya Sharma"
    odd = result()
    odd["entities"][0]["properties"]["name"] = "user12345"
    named = people.parse(odd, COMPANY)
    assert named and named.name == "Asha Verma"  # from the title line instead
    assert people.parse({"title": "x", "url": ""}, COMPANY) is None


# --- Facts, order and reasons ---


def test_role_hr_and_levels_come_from_the_title() -> None:
    def facts(title: str) -> q.Facts:
        person = people.parse(result(title=title), COMPANY)
        assert person
        return people.facts(person, TARGET, COLLEGE)

    engineer = facts("Senior Software Engineer")
    assert engineer.same_role(BACKEND) and engineer.levels == ("senior",)
    recruiter = facts("Talent Acquisition Partner")
    assert recruiter.is_hr and recruiter.sub_role == roles.RECRUITING
    assert recruiter.in_city
    hr = facts("HR Business Partner")
    assert hr.is_hr and hr.sub_role == roles.HR_ROLE
    assert facts("Senior Product Manager").levels == ("senior",)  # not a people manager
    assert facts("Engineering Manager").levels == ("manager",)
    assert not facts("Sales Executive").same_role(BACKEND)


def test_bangalore_and_bengaluru_are_the_same_city() -> None:
    person = people.parse(result(location={"name": "Bangalore Urban, India"}), COMPANY)
    assert person and people.facts(person, TARGET, COLLEGE).in_city


def _found(*items: dict[str, Any]) -> list[tuple[people.Person, q.Facts]]:
    out = []
    for item in items:
        person = people.parse(item, COMPANY)
        assert person
        out.append((person, people.facts(person, TARGET, COLLEGE)))
    return out


def test_alumni_first_then_long_in_the_role_then_the_role_then_hr_then_the_rest() -> None:
    alumni = [
        result(f"Alum {n}", "Analyst", ident=f"a{n}", schools=("BIT Mesra",))
        for n in ("Ana", "Bea", "Cy", "Dev")
    ]
    found = _found(
        result("Sam Sales", "Sales Executive", ident="s", start="2015-01"),
        result("Rita Recruiter", "Technical Recruiter", ident="r"),
        result("Eve Engineer", "Software Engineer", ident="e", start="2025-06"),
        result("Ola Oldtimer", "Senior Software Engineer", ident="o", start="2019-01"),
        *alumni,
    )
    picks = people.choose(found, TARGET)
    assert [p.bucket for p in picks] == [
        q.ALUMNI, q.ALUMNI, q.ALUMNI, q.ALUMNI, q.TENURE_SAME_ROLE, q.SAME_ROLE, q.HR_CITY,
        q.LONGEST,
    ]  # fmt: skip
    assert [p.person.id for p in picks][4:] == ["o", "e", "r", "s"]


def test_everyone_found_is_kept_and_every_alum_comes_first() -> None:
    found = _found(
        result("Sam Sales", "Sales Executive", ident="s", start="2015-01"),
        result("Rita Recruiter", "Technical Recruiter", ident="r"),
        *(
            result(f"Alum {n}", "Analyst", ident=f"a{n}", schools=("BIT Mesra",))
            for n in ("Ana", "Bea", "Cy", "Dev", "Ida")
        ),
        result("Eve Engineer", "Software Engineer", ident="e", start="2025-06"),
    )
    picks = people.choose(found, TARGET)
    assert len(picks) == len(found) == 8
    assert [p.bucket for p in picks] == [
        q.ALUMNI, q.ALUMNI, q.ALUMNI, q.ALUMNI, q.ALUMNI, q.SAME_ROLE, q.HR_CITY, q.LONGEST,
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("title", "same"),
    [
        ("Founding Engineer", True),
        ("Principal Engineer", True),
        ("Engineer II", True),
        ("Senior AI Engineer", True),
        ("Technical Support Engineer (APAC)", False),
        ("Sales Engineer", False),
        ("Solutions Engineer", False),
        ("Data Engineer", False),
        ("Engineering Manager", False),
        ("Senior Software Developer", True),
        ("Developer Advocate", False),
        ("Head of Developer Experience", False),
    ],
)
def test_plain_engineer_titles_are_the_same_role_but_not_support_or_sales(
    title: str, same: bool
) -> None:
    person = people.parse(result(title=title), COMPANY)
    assert person
    assert people.facts(person, TARGET, COLLEGE).same_role(BACKEND) is same


def test_a_shared_past_employer_is_named_as_the_user_writes_it() -> None:
    person = people.parse(result(past=("CONTOSO ANALYTICS PVT LTD",)), COMPANY)
    assert person
    assert people.worked_together(person, ["Fabrikam", "Contoso Analytics"]) == "Contoso Analytics"
    assert people.worked_together(person, ["Fabrikam"]) == ""
    # Their own company isn't a past employer, even if the user interned there.
    assert people.worked_together(person, ["Northwind Labs"]) == ""


# --- Mix-ups found on 2026-12-25 ---

IIT = "Indian Institute of Technology"
NIT = "National Institute of Technology"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (f"{IIT}, Bombay", f"{IIT}, Delhi"),
        (f"{NIT}, Warangal", f"{NIT}, Silchar"),
        (f"{NIT}, Warangal", f"{NIT} Karnataka"),
        (f"{IIT}, Bombay", IIT),  # which one?
        ("Amity University, Noida", "Amity University, Jaipur"),
        ("Birla Institute of Technology, Mesra", "Birla Institute of Technology, Patna"),
    ],
)
def test_another_campus_is_another_college(a: str, b: str) -> None:
    assert not people.same_school(a, b) and not people.same_school(b, a)
    profile = f"B.Tech, {b}, 2019"
    assert not people.names_school(profile, people.College.of(a).phrases)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (f"{IIT}, Bombay", "IIT Bombay"),
        (f"{IIT}, Bombay", f"{IIT} Bombay"),
        ("Birla Institute of Technology, Mesra, Ranchi", "Birla Institute of Technology, Ranchi"),
        ("Birla Institute of Technology, Mesra, Ranchi", "BIT Mesra"),
        ("Birla Institute of Technology, Mesra", "Birla Institute of Technology"),
    ],
)
def test_the_same_campus_still_matches(a: str, b: str) -> None:
    assert people.same_school(a, b) and people.same_school(b, a)


@pytest.mark.parametrize(
    ("company", "domain", "theirs", "same"),
    [
        ("Tech Mahindra", "", "Tech Mahindra Ltd", True),
        ("Tech Mahindra", "", "Mahindra Finance", False),
        ("Mahindra", "", "Mahindra Finance", False),
        ("Tata Technologies", "", "Tata Consultancy Services", False),
        ("Tata Technologies", "", "Tata Technologies Ltd.", True),
        ("Tata Consultancy Services (TCS)", "", "Tata Consultancy Services", True),
        ("Tata Consultancy Services", "", "TCS", True),
        ("TCS", "tcs.com", "Tata Consultancy Services", True),
        ("TCS", "tcs.com", "Tata Consultancy Services Limited", True),
        ("HCLTech", "hcltech.com", "HCL Technologies", True),
        ("HCL Technologies", "", "HCLTech", True),
        ("Northwind", "", "Northwind (YC W22)", True),
        ("Razor", "", "Razorpay", False),
        ("The Souled Store", "", "Souled Store", True),
    ],
)
def test_companies_with_names_alike(company: str, domain: str, theirs: str, same: bool) -> None:
    assert people.Company.of(company, domain).matches(theirs) is same


def test_time_at_a_company_counts_from_the_first_role_there() -> None:
    found = result(title="Engineering Manager", start="2025-10")
    history = found["entities"][0]["properties"]["workHistory"]

    def role(start: str, end: str) -> dict[str, Any]:
        dates = {"from": start, "to": end}
        return {"title": "Engineer", "company": {"name": "Northwind Labs"}, "dates": dates}

    history += [role("2021-06", "2025-10"), role("2019-06", "2021-05")]
    person = people.parse(found, COMPANY)
    assert person is not None and person.start == date(2019, 6, 1)
    # Someone who left and came back joined when they came back.
    history[2]["dates"]["to"] = "2020-01"
    person = people.parse(found, COMPANY)
    assert person is not None and person.start == date(2021, 6, 1)


@pytest.mark.parametrize(
    ("title", "levels"),
    [
        ("Founder's Office Intern", ()),
        ("Executive Assistant to CEO", ()),
        ("Program Lead, Office of the CTO", ("senior",)),
        ("Co-Founder & CTO", ("cxo",)),
        ("Engineering Manager", ("manager",)),
    ],
)
def test_working_for_a_founder_is_not_being_one(title: str, levels: tuple[str, ...]) -> None:
    assert people.levels(title) == levels


def test_freelancing_is_not_a_shared_employer() -> None:
    person = people.parse(result(past=("Freelance", "Self-employed", "Ledgerly")), COMPANY)
    assert person is not None
    assert people.worked_together(person, ["Freelance", "Self Employed"]) == ""
    assert people.worked_together(person, ["Freelancer", "Ledgerly"]) == "Ledgerly"
