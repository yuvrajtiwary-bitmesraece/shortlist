# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The referrers card (delta 2026-12-08): five searches at once, the best 20 people
with the headings taking turns, and each page under headings. All names are made up."""

from shortlist.referrers import query as q
from shortlist.referrers import roles, services, views
from shortlist.referrers.models import ReferrerCandidate


def card(name: str, **fields: object) -> views.Card:
    person = ReferrerCandidate(full_name=name, **{"bucket": q.LONGEST, **fields})
    return views.Card(person=person, first_name=name.split()[0], note=None, referral=None,
                      shortened="")  # fmt: skip


def test_people_go_under_headings_in_order_and_keep_their_rank() -> None:
    cards = [
        card("Omar Other", title_levels=["senior"]),
        card("Lena Lead", title_levels=["cxo"], role="engineering"),
        card("Rita Recruiter", role=roles.RECRUITING, bucket=q.HR_CITY),
        card("Hari HR", role=roles.HR_ROLE),
        card("Sam Same", bucket=q.SAME_ROLE, title_levels=["manager"]),
        card("Tia Tenure", bucket=q.TENURE_SAME_ROLE),
        card("Ana Alum", alumni=True, bucket=q.SAME_ROLE),
        card("Max Manager", title_levels=["manager"]),
    ]
    found = views.groups(cards, college="BIT Mesra", company="Northwind Labs")
    assert [(g.label, [c.person.full_name for c in g.cards]) for g in found] == [
        ("From BIT Mesra", ["Ana Alum"]),
        ("Same role", ["Sam Same", "Tia Tenure"]),
        ("Recruiters and HR", ["Rita Recruiter", "Hari HR"]),
        ("Founders, leaders and managers", ["Lena Lead", "Max Manager"]),
        ("Others at Northwind Labs", ["Omar Other"]),
    ]


def test_only_headings_with_people_show() -> None:
    found = views.groups([card("Omar Other")], college="", company="")
    assert [g.label for g in found] == ["Others"]
    assert views.groups([], college="BIT Mesra", company="Northwind Labs") == []


def test_five_searches_for_an_engineering_job_with_a_college_and_city() -> None:
    asks = services.exa_asks(
        "Northwind Labs", "BIT Mesra", roles.for_category("backend"), "Bengaluru"
    )
    assert [a.step for a in asks] == [q.ALUMNI, q.SAME_ROLE, "leaders", q.HR_CITY, "anyone"]
    queries = [a.query for a in asks]
    assert "founders, engineering managers and tech leads at Northwind Labs" in queries
    assert "people who work at Northwind Labs in Bengaluru" in queries
    assert [a.highlight for a in asks if a.highlight] == ["studied at BIT Mesra"]


def test_without_a_college_role_or_city_the_searches_still_cover_the_company() -> None:
    asks = services.exa_asks("Northwind Labs", "", None, "")
    assert [a.query for a in asks] == [
        "founders, engineering managers and tech leads at Northwind Labs",
        "recruiters and talent acquisition at Northwind Labs",
        "people who work at Northwind Labs",
    ]
    product = services.exa_asks("Northwind Labs", "", roles.for_category("product_management"), "")
    assert "founders and leaders at Northwind Labs" in [a.query for a in product]


def test_the_headings_take_turns_so_each_page_mixes_them() -> None:
    same = [card(f"Same {n}", bucket=q.SAME_ROLE).person for n in range(12)]
    hr = [card(f"Hr {n}", role=roles.RECRUITING).person for n in range(3)]
    leads = [card(f"Lead {n}", title_levels=["cxo"]).person for n in range(3)]
    others = [card(f"Other {n}").person for n in range(3)]
    alumni = [card("Ana Alum", alumni=True).person]
    order = services.draft([*same, *hr, *leads, *others, *alumni])
    names = [c.full_name for c in order]
    # The pattern is alumni, same, HR, alumni, same, leader, same, other; there's only
    # 1 alum, so the other alumni turns are skipped.
    assert names[:10] == [
        "Ana Alum", "Same 0", "Hr 0", "Same 1", "Lead 0", "Same 2", "Other 0",
        "Same 3", "Hr 1", "Same 4",
    ]  # fmt: skip
    assert sorted(names) == sorted(c.full_name for c in [*same, *hr, *leads, *others, *alumni])
