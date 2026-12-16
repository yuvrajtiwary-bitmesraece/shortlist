# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Referrers (spec 3.9) without a database: the role lists, buckets, ranking and reasons,
and the free LinkedIn links. Exa's people search has its own tests (test_exa_people.py,
integration/test_referrers_exa.py)."""

import re
from datetime import date
from pathlib import Path

import pytest

from shortlist.referrers import links, ranking, roles
from shortlist.referrers import query as q

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 7)
BACKEND = roles.ROLE_MAP["backend"]
FULL = q.Target(domain="northwind.example", today=TODAY, role=BACKEND, city="bengaluru")


def facts(**overrides: object) -> q.Facts:
    base: dict[str, object] = {
        "id": "p1",
        "role": "engineering",
        "sub_role": "software",
        "levels": (),
        "start": None,
        "alumni": False,
        "in_city": False,
    }
    return q.Facts(**{**base, **overrides})  # type: ignore[arg-type]


# --- Roles: on Shortlist's lists, and EarlyBird's categories ---


def test_every_mapped_role_and_sub_role_is_on_the_lists() -> None:
    for target in roles.ROLE_MAP.values():
        assert target.role in roles.ROLES
        assert set(target.sub_roles) <= roles.SUB_ROLES[target.role]
    assert roles.HR_ROLE in roles.ROLES
    assert roles.RECRUITING in roles.SUB_ROLES[roles.HR_ROLE]
    assert set(roles.SENIOR_LEVELS) <= roles.LEVELS
    assert {level for level, _ in roles.LEVEL_TAGS} <= roles.LEVELS


def test_every_role_category_but_other_is_mapped() -> None:
    schema = (REPO / "ai" / "shortlist_ai" / "jobs" / "schema.py").read_text(encoding="utf-8")
    block = schema.split("RoleCategory = Literal[", 1)[1].split("]", 1)[0]
    categories = set(re.findall(r'"([a-z_]+)"', block))
    assert categories - {"other"} == set(roles.ROLE_MAP)
    assert roles.for_category("other") is None and roles.for_category("") is None
    assert roles.for_category(" Backend ") is BACKEND


# --- Dates and buckets ---


def test_a_leap_day_goes_back_to_28_february() -> None:
    assert q.years_before(date(2028, 2, 29), 3) == date(2025, 2, 28)


@pytest.mark.parametrize(
    ("value", "parsed"),
    [
        ("2022-03-15", date(2022, 3, 15)),
        ("2022-03", date(2022, 3, 1)),
        ("2022", date(2022, 1, 1)),
        ("", None),
        (None, None),
        ("2022-13", None),
        ("soon", None),
    ],
)
def test_dates(value: object, parsed: date | None) -> None:
    assert q.parse_date(value) == parsed


def test_the_city_matches_both_spellings() -> None:
    assert FULL.cities == ("bengaluru", "bangalore")
    assert q.Target(domain="", today=TODAY, city="pune").cities == ("pune",)
    assert q.Target(domain="", today=TODAY).cities == ()


def test_buckets_come_from_the_record() -> None:
    long_ago, lately = date(2022, 3, 1), date(2025, 6, 1)
    assert q.classify(facts(start=long_ago), FULL) == q.TENURE_SAME_ROLE
    assert q.classify(facts(start=lately), FULL) == q.SAME_ROLE
    hr = facts(role=roles.HR_ROLE, sub_role=roles.RECRUITING, in_city=True)
    assert q.classify(hr, FULL) == q.HR_CITY
    assert q.classify(facts(role=roles.HR_ROLE, sub_role=roles.RECRUITING), FULL) == q.LONGEST
    assert q.classify(facts(role="sales", sub_role=""), FULL) == q.LONGEST


# --- Ranking and reasons ---


def test_reasons_come_from_the_record() -> None:
    labels = {"company": "Northwind Labs", "college": "EIT", "city": "Bengaluru"}
    meera = facts(levels=("senior",), start=date(2022, 3, 1), alumni=True, in_city=True)
    assert ranking.reasons(meera, "alumni", FULL, **labels) == [
        "From EIT",
        "4 yrs at Northwind Labs",
        "Same role",
        "Senior",
    ]
    rohan = facts(levels=("manager",), start=date(2019, 6, 1))
    assert ranking.reasons(rohan, "tenure_same_role", FULL, **labels) == [
        "7 yrs at Northwind Labs",
        "Same role",
        "Manager",
    ]
    arjun = facts(role=roles.HR_ROLE, sub_role=roles.RECRUITING, start=date(2024, 5, 1))
    assert ranking.reasons(arjun, "hr_city", FULL, **labels) == [
        "2 yrs at Northwind Labs",
        "Recruiter · Bengaluru",
    ]


def test_less_than_a_year_has_no_tenure_tag() -> None:
    f = facts(start=date(2026, 6, 1))
    tags = ranking.reasons(f, "same_role", FULL, company="N", college="", city="")
    assert tags == ["Same role"]


def test_groups_come_in_order_then_longest_tenure() -> None:
    rows = [
        ("same_role", date(2024, 1, 1), "software", ("senior",)),
        ("alumni", date(2023, 1, 1), "software", ()),
        ("same_role", date(2020, 1, 1), "software", ()),
        ("alumni", date(2021, 1, 1), "software", ()),
        ("hr_city", date(2019, 1, 1), "human_resources", ()),
        ("hr_city", date(2022, 1, 1), "recruiting", ()),
    ]
    ordered = sorted(rows, key=lambda r: ranking.sort_key(*r))
    # Within "same role" senior levels come first; within HR, recruiters.
    assert ordered == [rows[3], rows[1], rows[0], rows[2], rows[5], rows[4]]


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("senior sde ii", "Senior SDE II"),
        ("technical recruiter", "Technical Recruiter"),
        ("VP, Engineering", "VP, Engineering"),
        ("", ""),
    ],
)
def test_titles_are_title_cased(raw: str, shown: str) -> None:
    assert ranking.words_title(raw) == shown


@pytest.mark.parametrize(
    ("full", "first"),
    [
        ("Meera Iyer", "Meera"),
        ("A. Kumar", ""),
        ("", ""),
        ("O'Neil Das", "O'Neil"),
        ("Dr. Rahul Sharma", "Rahul"),
        ("Mr Ravi Teja", "Ravi"),
        ("Dr. K. Rao", ""),
        ("Prof", "Prof"),
    ],
)
def test_first_names(full: str, first: str) -> None:
    assert ranking.first_name(full) == first


@pytest.mark.parametrize(
    ("raw", "url"),
    [
        ("linkedin.com/in/meera-iyer", "https://www.linkedin.com/in/meera-iyer"),
        ("https://www.linkedin.com/in/meera-iyer/", "https://www.linkedin.com/in/meera-iyer"),
        ("javascript:alert(1)", ""),
        ("linkedin.com.evil.example/in/x", ""),
        ("linkedin.com/company/northwind", ""),
        ("linkedin.com/in/x/../../feed", ""),
        (True, ""),
        (None, ""),
    ],
)
def test_only_real_linkedin_profiles_get_a_button(raw: object, url: str) -> None:
    assert ranking.linkedin_profile(raw) == url


# --- Free LinkedIn links ---


@pytest.mark.parametrize(
    ("location", "city"),
    [
        ("Bengaluru, Karnataka, India", "Bengaluru"),
        ("Pune (Hybrid)", "Pune"),
        ("Remote", ""),
        ("Remote - India", ""),
        ("Noida / Gurugram", "Noida"),
        ("Hybrid - Mumbai", "Mumbai"),
        ("", ""),
    ],
)
def test_the_jobs_city(location: str, city: str) -> None:
    assert links.city_of(location) == city


def test_free_links_need_no_credits_and_never_scrape() -> None:
    found = links.free_links(
        company="Northwind Labs", role=BACKEND, city="Bengaluru", college="BIT Mesra"
    )
    assert [(link.label, link.url) for link in found] == [
        (
            "People from BIT Mesra at Northwind Labs",
            "https://www.linkedin.com/search/results/people/?keywords=Northwind+Labs+BIT+Mesra",
        ),
        (
            "Northwind Labs engineers",
            "https://www.linkedin.com/search/results/people/"
            "?keywords=Northwind+Labs+backend+engineer",
        ),
        (
            "Northwind Labs recruiters",
            "https://www.linkedin.com/search/results/people/"
            "?keywords=Northwind+Labs+recruiter+Bengaluru",
        ),
    ]
    bare = links.free_links(company="Northwind", role=None, city="", college="")
    assert [link.label for link in bare] == ["People at Northwind", "Northwind recruiters"]
    assert links.free_links(company="", role=None, city="", college="") == []


def test_network_links_filter_to_your_connections_first() -> None:
    """LinkedIn's own 1st- and 2nd-degree filters, opened in the user's browser (delta
    2026-12-09): Shortlist never sees who they know."""
    found = links.network_links(company="Northwind Labs")
    assert [(link.label, link.url) for link in found] == [
        (
            "Your connections at Northwind Labs",
            f"{links.SEARCH_URL}?keywords=Northwind+Labs"
            "&network=%5B%22F%22%5D&origin=FACETED_SEARCH",
        ),
        (
            "Friends of your connections at Northwind Labs",
            f"{links.SEARCH_URL}?keywords=Northwind+Labs"
            "&network=%5B%22S%22%5D&origin=FACETED_SEARCH",
        ),
    ]
    named = links.network_links(company="Parsewave.ai")
    assert named[0].url.startswith(f"{links.SEARCH_URL}?keywords=Parsewave&")
    assert links.network_links(company="") == []


def test_free_links_search_a_website_named_company_by_its_name() -> None:
    """LinkedIn's people say "Parsewave", not "Parsewave.ai" (delta 2026-12-09)."""
    found = links.free_links(company="Parsewave.ai", role=None, city="", college="")
    assert [(link.label, link.url) for link in found] == [
        ("People at Parsewave.ai", f"{links.SEARCH_URL}?keywords=Parsewave"),
        ("Parsewave.ai recruiters", f"{links.SEARCH_URL}?keywords=Parsewave+recruiter"),
    ]
