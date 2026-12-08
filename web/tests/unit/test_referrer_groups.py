"""The referrers card with everyone at the company (delta 2026-12-08): six searches at
once, and the people under headings. All names here are made up."""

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


def test_six_searches_for_an_engineering_job_with_a_college_and_city() -> None:
    asks = services.exa_asks(
        "Northwind Labs", "BIT Mesra", roles.for_category("backend"), "Bengaluru"
    )
    assert [a.step for a in asks] == [
        q.ALUMNI, q.SAME_ROLE, "managers", "leaders", q.HR_CITY, "anyone",
    ]  # fmt: skip
    queries = [a.query for a in asks]
    assert "founders and leaders at Northwind Labs" in queries
    assert "people who work at Northwind Labs in Bengaluru" in queries
    assert [a.highlight for a in asks if a.highlight] == ["studied at BIT Mesra"]


def test_without_a_college_role_or_city_the_searches_still_cover_the_company() -> None:
    asks = services.exa_asks("Northwind Labs", "", None, "")
    assert [a.query for a in asks] == [
        "engineering managers and tech leads at Northwind Labs",
        "founders and leaders at Northwind Labs",
        "recruiters and talent acquisition at Northwind Labs",
        "people who work at Northwind Labs",
    ]
