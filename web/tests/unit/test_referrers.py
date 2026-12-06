"""Referrers (spec 3.9) without a database: the exact query for each cascade step, the
cascade (size = empty slots, exclusions, the alumni cap, the relaxed pass, credits),
ranking and reasons, the free LinkedIn links, and the PDL client against fixtures."""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from shortlist.referrers import cascade, links, pdl, ranking, roles
from shortlist.referrers import query as q

REPO = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "pdl"
TODAY = date(2026, 12, 7)
BACKEND = roles.ROLE_MAP["backend"]
FULL = q.Target(
    domain="northwind.example",
    today=TODAY,
    school="example institute of technology",
    role=BACKEND,
    city="bengaluru",
)
COMMON = [
    {"term": {"job_company_website": "northwind.example"}},
    {"range": {"job_last_verified": {"gte": "2026-06-10"}}},  # 180 days before 7 Dec 2026
    {"exists": {"field": "linkedin_url"}},
]
SOFTWARE = {"terms": {"job_title_sub_role": ["software", "web"]}}
ENG_OR_HR = {"terms": {"job_title_role": ["engineering", "human_resources"]}}


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --- Roles: checked against PDL's canonical lists and EarlyBird's categories ---


def test_every_mapped_role_and_sub_role_is_on_pdls_lists() -> None:
    for target in roles.ROLE_MAP.values():
        assert target.role in roles.PDL_ROLES
        assert set(target.sub_roles) <= roles.PDL_SUB_ROLES[target.role]
    assert roles.HR_ROLE in roles.PDL_ROLES
    assert roles.RECRUITING in roles.PDL_SUB_ROLES[roles.HR_ROLE]
    assert set(roles.SENIOR_LEVELS) <= roles.PDL_LEVELS
    assert {level for level, _ in roles.LEVEL_TAGS} <= roles.PDL_LEVELS


def test_every_role_category_but_other_is_mapped() -> None:
    schema = (REPO / "ai" / "shortlist_ai" / "jobs" / "schema.py").read_text(encoding="utf-8")
    block = schema.split("RoleCategory = Literal[", 1)[1].split("]", 1)[0]
    categories = set(re.findall(r'"([a-z_]+)"', block))
    assert categories - {"other"} == set(roles.ROLE_MAP)
    assert roles.for_category("other") is None and roles.for_category("") is None
    assert roles.for_category(" Backend ") is BACKEND


# --- The query for each step (exact JSON) ---


def test_the_first_pass_runs_in_the_specs_order() -> None:
    assert [s.name for s in q.steps(FULL)] == [
        "alumni",
        "tenure_same_role",
        "same_role",
        "hr_city",
        "longest_5y",
        "longest",
    ]


def test_steps_without_their_input_are_left_out() -> None:
    bare = q.Target(domain="northwind.example", today=TODAY)
    assert [s.name for s in q.steps(bare)] == ["longest_5y", "longest"]


def _body(name: str, t: q.Target = FULL, **kwargs: Any) -> dict[str, Any]:
    (step,) = [s for s in [*q.steps(t), q.relaxed_step(t)] if s.name == name]
    return q.query(step, t, **{"verified_days": q.RECENT_DAYS, **kwargs})


def test_alumni_query_excludes_people_already_shown() -> None:
    body = _body("alumni", exclude=["id-b", "id-a", "id-b"])
    assert body == {
        "bool": {
            "must": [
                *COMMON,
                {"term": {"education.school.name": "example institute of technology"}},
            ],
            "must_not": [{"terms": {"id": ["id-a", "id-b"]}}],
        }
    }


def test_tenure_query_uses_an_explicit_date_three_years_back() -> None:
    assert _body("tenure_same_role") == {
        "bool": {
            "must": [*COMMON, SOFTWARE, {"range": {"job_start_date": {"lte": "2023-12-07"}}}],
        }
    }


def test_same_role_prefers_senior_levels() -> None:
    assert _body("same_role") == {
        "bool": {
            "must": [*COMMON, SOFTWARE],
            "should": [{"terms": {"job_title_levels": ["manager", "director", "senior", "vp"]}}],
        }
    }


def test_hr_query_matches_the_city_in_both_spellings() -> None:
    assert _body("hr_city") == {
        "bool": {
            "must": [
                *COMMON,
                {"term": {"job_title_role": "human_resources"}},
                {"terms": {"location_locality": ["bengaluru", "bangalore"]}},
            ],
            "should": [{"term": {"job_title_sub_role": "recruiting"}}],
        }
    }
    pune = q.Target(domain="northwind.example", today=TODAY, city="pune")
    assert {"terms": {"location_locality": ["pune"]}} in _body("hr_city", pune)["bool"]["must"]


def test_longest_tenure_asks_for_five_years_first_then_anyone() -> None:
    long_ago = {"range": {"job_start_date": {"lte": "2021-12-07"}}}
    assert _body("longest_5y") == {"bool": {"must": [*COMMON, ENG_OR_HR, long_ago]}}
    assert _body("longest") == {"bool": {"must": [*COMMON, ENG_OR_HR]}}


def test_the_relaxed_pass_is_one_query_over_a_year() -> None:
    body = _body("relaxed", verified_days=q.RELAXED_DAYS)
    assert body["bool"]["must"][1] == {"range": {"job_last_verified": {"gte": "2025-12-07"}}}
    assert body["bool"]["must"][3] == ENG_OR_HR
    product = q.Target(domain="d.example", today=TODAY, role=roles.ROLE_MAP["product_management"])
    assert _body("relaxed", product)["bool"]["must"][3] == {
        "terms": {"job_title_role": ["engineering", "human_resources", "product"]}
    }


def test_engineering_managers_match_any_engineering_sub_role() -> None:
    t = q.Target(domain="d.example", today=TODAY, role=roles.ROLE_MAP["engineering_management"])
    assert {"term": {"job_title_role": "engineering"}} in _body("same_role", t)["bool"]["must"]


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
def test_pdl_dates(value: object, parsed: date | None) -> None:
    assert q.parse_date(value) == parsed


# --- The cascade ---


def person(n: int, **fields: Any) -> dict[str, Any]:
    return {
        "id": f"p{n}",
        "full_name": f"person {n}",
        "job_title_role": "engineering",
        "job_title_sub_role": "software",
        "linkedin_url": f"linkedin.com/in/p{n}",
        **fields,
    }


class Script:
    """A fake PDL: who each step's query returns, and a record of every call."""

    def __init__(self, replies: dict[str, list[dict[str, Any]]], left: int | None = None):
        self.replies = replies
        self.left = left
        self.calls: list[tuple[str, int, dict[str, Any]]] = []

    def step_of(self, body: dict[str, Any]) -> str:
        if body["bool"]["must"][1]["range"]["job_last_verified"]["gte"] == "2025-12-07":
            return "relaxed"
        for step in q.steps(FULL):
            if all(clause in body["bool"]["must"] for clause in step.must) and len(
                body["bool"]["must"]
            ) == len(COMMON) + len(step.must):
                return step.name
        raise AssertionError(body)

    def __call__(self, body: dict[str, Any], size: int) -> pdl.SearchResult:
        name = self.step_of(body)
        self.calls.append((name, size, body))
        people = self.replies.get(name, [])[:size]
        return pdl.SearchResult(people=people, credits_left=self.left, credits_spent=len(people))


def test_each_step_asks_only_for_the_empty_slots_and_stops_when_full() -> None:
    fetch = Script(
        {
            "alumni": [person(1), person(2)],
            "tenure_same_role": [person(3)],
            "same_role": [person(4), person(5), person(6)],
        }
    )
    out = cascade.run(FULL, fetch)
    assert [(name, size) for name, size, _ in fetch.calls] == [
        ("alumni", 3),
        ("tenure_same_role", 3),
        ("same_role", 2),
    ]
    assert [f.facts.id for f in out.found] == ["p1", "p2", "p3", "p4", "p5"]
    assert [f.bucket for f in out.found] == ["alumni"] * 2 + ["tenure_same_role"] + [
        "same_role"
    ] * 2
    assert out.credits_used == 5
    assert [s["returned"] for s in out.steps] == [2, 1, 2]


def test_people_found_earlier_are_excluded_from_later_steps() -> None:
    fetch = Script({"alumni": [person(1)], "tenure_same_role": [person(2)]})
    cascade.run(FULL, fetch, exclude={"old"})
    *_, body = fetch.calls[1]
    assert body["bool"]["must_not"] == [{"terms": {"id": ["old", "p1"]}}]


def test_the_relaxed_pass_runs_only_when_slots_are_still_empty() -> None:
    full = Script({"longest": [person(n) for n in range(5)]})
    cascade.run(FULL, full)
    assert "relaxed" not in [name for name, _, _ in full.calls]

    recruiter = person(
        3,
        job_title_role="human_resources",
        job_title_sub_role="recruiting",
        location_locality="bangalore",
    )
    short = Script({"longest": [person(1)], "relaxed": [person(2), recruiter]})
    out = cascade.run(FULL, short)
    name, size, body = short.calls[-1]
    assert (name, size) == ("relaxed", 4)
    assert body["bool"]["must"][1] == {"range": {"job_last_verified": {"gte": "2025-12-07"}}}
    # The relaxed pass sorts each person into a bucket by what their record shows.
    assert [f.bucket for f in out.found] == ["longest", "same_role", "hr_city"]


def test_alumni_are_capped_at_three() -> None:
    fetch = Script({"alumni": [person(n) for n in range(5)]})
    out = cascade.run(FULL, fetch)
    assert fetch.calls[0][1] == 3
    assert sum(f.bucket == "alumni" for f in out.found) == 3
    # Replacing someone: the list already has 3 alumni, so the step is skipped.
    again = Script({"alumni": [person(9)]})
    cascade.run(FULL, again, slots=1, alumni_taken=3)
    assert "alumni" not in [name for name, _, _ in again.calls]


def test_never_more_than_the_credits_left() -> None:
    fetch = Script({"alumni": [person(1), person(2)], "same_role": [person(3), person(4)]})
    out = cascade.run(FULL, fetch, budget=3)
    # Each ask is capped by the credits still left; with none left, the search stops.
    assert [(name, size) for name, size, _ in fetch.calls] == [
        ("alumni", 3),
        ("tenure_same_role", 1),
        ("same_role", 1),
    ]
    assert out.credits_used == 3 and len(out.found) == 3
    assert cascade.run(FULL, Script({}), budget=0).steps == []


def test_a_pdl_error_keeps_who_was_already_found() -> None:
    def fetch(body: dict[str, Any], size: int) -> pdl.SearchResult:
        if "education.school.name" in json.dumps(body):
            return pdl.SearchResult(people=[person(1)], credits_spent=1, credits_left=41)
        raise pdl.PDLError(pdl.BUSY)

    out = cascade.run(FULL, fetch)
    assert [f.facts.id for f in out.found] == ["p1"]
    assert out.error is not None and out.error.kind == pdl.BUSY
    assert out.credits_used == 1 and out.credits_left == 41


def test_a_slow_pdl_stops_the_search_early() -> None:
    ticks = iter([0.0, 1.0, 25.0])
    out = cascade.run(FULL, Script({"alumni": [person(1)]}), clock=lambda: next(ticks))
    assert out.stopped_early and len(out.steps) == 1


def test_records_without_an_id_or_seen_twice_are_skipped() -> None:
    fetch = Script({"alumni": [person(1), {**person(2), "id": ""}, person(1)]})
    out = cascade.run(FULL, fetch)
    assert [f.facts.id for f in out.found].count("p1") == 1
    assert "" not in [f.facts.id for f in out.found]


# --- Ranking and reasons ---


def test_reasons_come_from_the_record() -> None:
    (meera, rohan, arjun) = fixture("person_search.json")["data"]
    f = q.facts(meera, FULL)
    assert f.alumni and f.in_city and f.start == date(2022, 3, 1)
    labels = {"company": "Northwind Labs", "college": "EIT", "city": "Bengaluru"}
    assert ranking.reasons(f, "alumni", FULL, **labels) == [
        "From EIT",
        "4 yrs at Northwind Labs",
        "Same role",
        "Senior",
    ]
    assert ranking.reasons(q.facts(rohan, FULL), "tenure_same_role", FULL, **labels) == [
        "7 yrs at Northwind Labs",
        "Same role",
        "Manager",
    ]
    assert ranking.reasons(q.facts(arjun, FULL), "hr_city", FULL, **labels) == [
        "2 yrs at Northwind Labs",
        "Recruiter · Bengaluru",
    ]


def test_less_than_a_year_has_no_tenure_tag() -> None:
    f = q.facts(person(1, job_start_date="2026-06"), FULL)
    tags = ranking.reasons(f, "same_role", FULL, company="N", college="", city="")
    assert tags == ["Same role"]


def test_groups_come_in_order_then_longest_tenure_then_latest_verified() -> None:
    rows = [
        ("same_role", date(2024, 1, 1), date(2026, 11, 1), "software", ("senior",)),
        ("alumni", date(2023, 1, 1), date(2026, 1, 1), "software", ()),
        ("same_role", date(2020, 1, 1), date(2026, 11, 1), "software", ()),
        ("alumni", date(2021, 1, 1), date(2026, 1, 1), "software", ()),
        ("alumni", date(2021, 1, 1), date(2026, 6, 1), "software", ()),
    ]
    ordered = sorted(rows, key=lambda r: ranking.sort_key(*r))
    assert ordered == [rows[4], rows[3], rows[1], rows[0], rows[2]]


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
    [("Meera Iyer", "Meera"), ("A. Kumar", ""), ("", ""), ("O'Neil Das", "O'Neil")],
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
        (True, ""),  # how PDL shows hidden fields on free plans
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
        company="Northwind Labs",
        role=BACKEND,
        city="Bengaluru",
        school_linkedin_url="linkedin.com/school/example-institute",
    )
    assert [(link.label, link.url) for link in found] == [
        (
            "Your college alumni at Northwind Labs",
            "https://www.linkedin.com/school/example-institute/people/?keywords=Northwind+Labs",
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
    bare = links.free_links(company="Northwind", role=None, city="", school_linkedin_url="")
    assert [link.label for link in bare] == ["People at Northwind", "Northwind recruiters"]
    assert links.free_links(company="", role=None, city="", school_linkedin_url="") == []
    assert links.school_people("https://evil.example/school/x", "N") == ""


# --- The PDL client (respx; PDL's documented responses) ---

SEARCH = f"{pdl.BASE_URL}/person/search"
COMPANY = f"{pdl.BASE_URL}/company/clean"
SCHOOL = f"{pdl.BASE_URL}/school/clean"
KEY = "test-key-not-real-0000aaaa"


@respx.mock
def test_search_posts_the_query_with_the_key_in_a_header() -> None:
    route = respx.post(SEARCH).respond(
        json=fixture("person_search.json"),
        headers={"x-totallimit-remaining": "92", "x-call-credits-spent": "3"},
    )
    result = pdl.search(KEY, {"bool": {"must": []}}, 3)
    request = route.calls.last.request
    assert request.headers["X-Api-Key"] == KEY and KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["size"] == 3 and body["query"] == {"bool": {"must": []}}
    assert body["data_include"].split(",") == list(pdl.SEARCH_FIELDS)
    assert "emails" not in body["data_include"] and "phone" not in body["data_include"]
    assert result.people[0]["id"] == "FIXTUREaaaaaaaaaaaaaaa_0001"
    assert result.credits_left == 92 and result.credits_spent == 3 and result.total == 3


@respx.mock
def test_without_a_credits_header_each_person_is_one_credit() -> None:
    respx.post(SEARCH).respond(json=fixture("person_search.json"))
    result = pdl.search(KEY, {}, 3)
    assert result.credits_spent == 3 and result.credits_left is None


@respx.mock
def test_nobody_found_costs_nothing() -> None:
    respx.post(SEARCH).respond(404, json=fixture("error_404.json"))
    result = pdl.search(KEY, {}, 5)
    assert result.people == [] and result.credits_spent == 0


@pytest.mark.parametrize(
    ("status", "kind", "name"),
    [
        (401, pdl.INVALID, "error_401.json"),
        (403, pdl.INVALID, "error_401.json"),
        (402, pdl.OUT_OF_CREDITS, "error_402.json"),
        (500, pdl.UNAVAILABLE, "error_404.json"),
    ],
)
@respx.mock
def test_errors_become_plain_messages(status: int, kind: str, name: str) -> None:
    respx.post(SEARCH).respond(status, json=fixture(name))
    with pytest.raises(pdl.PDLError) as caught:
        pdl.search(KEY, {}, 5)
    assert caught.value.kind == kind and caught.value.message == pdl.MESSAGES[kind]
    assert KEY not in caught.value.message


@respx.mock
def test_429_waits_and_retries_once(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(pdl.time, "sleep", waits.append)
    route = respx.post(SEARCH)
    route.side_effect = [
        httpx.Response(429, json=fixture("error_429.json")),
        httpx.Response(200, json=fixture("person_search.json")),
    ]
    assert len(pdl.search(KEY, {}, 3).people) == 3
    assert waits == [pdl.RETRY_WAIT_S] and route.call_count == 2

    route.side_effect = [httpx.Response(429, json=fixture("error_429.json"))] * 2
    with pytest.raises(pdl.PDLError) as caught:
        pdl.search(KEY, {}, 3)
    assert (
        caught.value.kind == pdl.BUSY
        and caught.value.message == "PDL is busy. Try again in a minute."
    )


@respx.mock
def test_a_network_error_is_unavailable() -> None:
    respx.post(SEARCH).mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(pdl.PDLError) as caught:
        pdl.search(KEY, {}, 1)
    assert caught.value.kind == pdl.UNAVAILABLE


@respx.mock
def test_the_company_cleaner_gives_the_website_pdl_uses() -> None:
    route = respx.get(COMPANY).respond(json=fixture("company_clean.json"))
    company = pdl.clean_company(KEY, name="Northwind Labs")
    assert route.calls.last.request.url.params["name"] == "Northwind Labs"
    assert company == pdl.Company(
        name="northwind labs",
        domain="northwind.example",
        linkedin_url="linkedin.com/company/northwind-labs-fixture",
    )
    respx.get(COMPANY).respond(404, json=fixture("error_404.json"))
    assert pdl.clean_company(KEY, name="Nobody Inc") is None


@respx.mock
def test_the_school_cleaner_gives_the_canonical_name() -> None:
    respx.get(SCHOOL).respond(json=fixture("school_clean.json"))
    school = pdl.clean_school(KEY, name="EIT Ranchi")
    assert school == pdl.School(
        name="example institute of technology",
        linkedin_url="linkedin.com/school/example-institute-fixture",
    )


@respx.mock
def test_checking_a_key_spends_no_credits() -> None:
    route = respx.get(COMPANY).respond(
        json=fixture("company_clean.json"), headers={"x-totallimit-remaining": "100"}
    )
    assert pdl.check_key(KEY) == 100
    assert route.calls.last.request.url.params["website"] == pdl.KEY_CHECK_WEBSITE
    assert [str(c.request.url).split("?")[0] for c in respx.calls] == [COMPANY]  # no search
    respx.get(COMPANY).respond(401, json=fixture("error_401.json"))
    with pytest.raises(pdl.PDLError):
        pdl.check_key(KEY)


@pytest.mark.parametrize(
    ("website", "domain"),
    [
        ("https://www.Razorpay.com/careers", "razorpay.com"),
        ("razorpay.com", "razorpay.com"),
        ("www.razorpay.com", "razorpay.com"),
        ("", ""),
    ],
)
def test_domains(website: str, domain: str) -> None:
    assert pdl.domain_of(website) == domain


def test_search_size_stays_within_pdls_limits() -> None:
    with pytest.raises(ValueError, match="from 1 to 100"):
        pdl.search(KEY, {}, 0)
