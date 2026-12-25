# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Deterministic claim checks and the critic (spec 3.6 nodes 7-8)."""

from typing import Any

import pytest

from shortlist_ai.verify.checks import bullet_problems, unsupported_skills
from shortlist_ai.verify.critic import critique, starts_with_action_verb
from shortlist_ai.verify.terms import (
    canonical_term,
    display_name,
    number_supported,
    numbers_in,
    terms_in,
    vocabulary,
)

from .resume_data import E, bullet, content


def test_alias_list_loads_and_no_spelling_names_two_terms() -> None:
    owners: dict[str, str] = {}
    for canonical, spellings in vocabulary().items():
        assert canonical.casefold() in {s.casefold() for s in spellings}
        for spelling in spellings:
            key = spelling.casefold()
            assert owners.setdefault(key, canonical) == canonical, spelling
    assert len(vocabulary()) >= 100
    # Ambiguous words are left out on purpose: they'd flag honest bullets.
    for word in ("r", "c", "node", "transformers"):
        assert word not in owners


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Moved the API to Postgres", {"postgresql"}),
        ("Built it in node.js and Express.js", {"node.js", "express"}),
        ("Wrote C++ and C# services", {"c++", "c#"}),
        ("Shipped a React Native app", {"react native", "react"}),
        ("Used RESTful services and gRPC", {"rest", "grpc"}),
        ("Containerized the workers", {"docker"}),
        ("Go to market with a team of 3", set()),
        # Names that are also everyday words count only when written as a name.
        ("Wrote Go and Rust services", {"golang", "rust-lang"}),
        ("Ran the go-live and the Go-Live checklist", set()),
        ("Wrote the Go/No-Go review", set()),
        ("Took the helm, removed rust and let teams go faster", set()),
        ("Deployed with Helm on an Oracle database", {"helm", "oracle"}),
        ("Encrypted customer data at rest and in transit", set()),
        ("Automated the rest of the release and helped teams react faster", set()),
        ("Sent swift replies, showed that students excel at maths", set()),
        ("Interned at American Express in Spring 2026", set()),
        ("Modelled a snowflake schema and airflow over a wing", set()),
        ("Used lambda expressions in Java", {"java"}),
        ("Wrote REST endpoints in Express and Spring", {"rest", "express", "spring"}),
        ("Wrote AWS lambda functions and an Airflow job", {"lambda", "airflow", "aws"}),
        ("Reached the reactor core", set()),  # no match inside a longer word
        ("Wrote TypeScript", {"typescript"}),
    ],
)
def test_terms_in_finds_every_spelling_on_word_boundaries(text: str, expected: set[str]) -> None:
    assert terms_in(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # In the user's own words, small letters still name the tool...
        ("built the rest layer in express, moved the ui to react", {"express", "react"}),
        ("rest endpoints, swift, excel, angular, spring, lambda, spark", {
            "rest", "swift", "excel", "angular", "spring", "lambda", "spark"}),
        ("Owned the REST layer", {"rest"}),
        ("Cut reporting time with Excel in 2 weeks", {"excel"}),
        # ... unless the words around it say otherwise.
        ("encrypted payments data at rest, wrote the rest of the tests", set()),
        ("wrote alerts so teams react faster, with swift replies", set()),
        ("measured angular velocity and airflow over the wing", set()),
        ("spring 2025 semester", set()),
    ],
)  # fmt: skip
def test_the_users_own_words_name_a_tool_in_any_case(text: str, expected: set[str]) -> None:
    assert terms_in(text, any_case=True) == expected


def test_an_everyday_word_is_no_proof_of_a_tool() -> None:
    line = "Built REST APIs for payments"
    assert bullet_problems(line, ["Encrypted payments data at rest"]) == [
        '"REST" isn\'t in the evidence it cites.'
    ]
    assert bullet_problems(line, ["built rest apis for payments"]) == []


def test_display_names_and_canonical_lookup() -> None:
    assert display_name("postgresql") == "PostgreSQL"
    assert canonical_term("postgres") == "postgresql"
    assert canonical_term(" K8s ") == "kubernetes"
    assert canonical_term("Haskell") is None


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("served 2,000 merchants", [(2000.0, "")]),
        ("served 2k merchants", [(2000.0, "")]),
        ("raised coverage from 55% to 85 percent", [(55.0, "%"), (85.0, "%")]),
        ("made it 3x faster", [(3.0, "x")]),
        ("1.5 lakh users", [(150000.0, "")]),
        ("cut p95 latency in v2.0", []),
        ("10+ services", [(10.0, "")]),
        # Indian digit grouping, and every way people write a scale.
        ("1,00,000 users and 12,50,000 rows", [(100000.0, ""), (1250000.0, "")]),
        ("1,23,45,678 events", [(12345678.0, "")]),
        ("2 lakhs, 3 Crores, 4 lac", [(200000.0, ""), (30000000.0, ""), (400000.0, "")]),
        ("5 Million, 6 billion, 7B, 8L", [(5e6, ""), (6e9, ""), (7e9, ""), (8e5, "")]),
        ("50 per cent", [(50.0, "%")]),
        ("16 GB on 2 B2B sites", [(16.0, ""), (2.0, "")]),
        ("$1,234.50", [(1234.5, "")]),
        # The unit at the end of a range belongs to both ends.
        ("10-20%", [(10.0, "%"), (20.0, "%")]),
        ("from 2 to 3x", [(2.0, "x"), (3.0, "x")]),
        ("between 10 and 20%", [(10.0, "%"), (20.0, "%")]),
        ("1\u20132 million", [(1e6, ""), (2e6, "")]),
        ("500-2k", [(500.0, ""), (2000.0, "")]),  # 500, not 500k
        ("5 to 10k users", [(5.0, ""), (10000.0, "")]),  # can be read either way: left alone
        ("a team of 5 - 20% faster", [(5.0, ""), (20.0, "%")]),  # a dash, not a range
        ("5 services and 20% less", [(5.0, ""), (20.0, "%")]),
    ],
)
def test_numbers_in_reads_values_and_units(text: str, values: list[tuple[float, str]]) -> None:
    assert [(n.value, n.unit) for n in numbers_in(text)] == values


def test_a_number_matches_by_value_and_unit() -> None:
    evidence = numbers_in("served 2,000 merchants; coverage 35%")
    (two_k,) = numbers_in("2k")
    (bare,) = numbers_in("35")
    (percent,) = numbers_in("35%")
    (times,) = numbers_in("35x")
    assert number_supported(two_k, evidence)
    assert number_supported(bare, evidence)  # a bare number may drop the unit
    assert number_supported(percent, evidence)
    assert not number_supported(times, evidence)
    assert not number_supported(percent, numbers_in("35 services"))


@pytest.mark.parametrize(
    ("evidence", "bullet"),
    [
        ("Served 1,00,000 users", "Served 100,000 users"),
        ("Served 1,00,000 users", "Served 1 lakh users"),
        ("Served 2 lakhs users", "Served 2,00,000 users"),
        ("Processed 5 Million rows", "Processed 5M rows"),
        ("Cut cost by 10-20%", "Cut cost by 10% to 20%"),
    ],
)
def test_the_same_number_written_another_way_passes(evidence: str, bullet: str) -> None:
    assert bullet_problems(bullet, [evidence]) == []


@pytest.mark.parametrize(
    ("evidence", "bullet", "caught"),
    [
        # Read as "5" and "00,000", this passed on the 5 cities.
        ("Served 2,00,000 users in 5 cities", "Served 5,00,000 users", "5,00,000"),
        ("Served users in 5 cities", "Served 5 lakhs users", "5 lakhs"),
        ("Processed 3 million rows with 3 jobs", "Processed 3 billion rows", "3 billion"),
    ],
)
def test_a_bigger_number_never_hides_behind_a_small_one(
    evidence: str, bullet: str, caught: str
) -> None:
    assert bullet_problems(bullet, [evidence]) == [f'"{caught}" isn\'t in the evidence it cites.']


def test_bullet_problems_lists_each_new_number_and_term() -> None:
    evidence = ["Built REST APIs in Django for the payments ledger serving 2,000 merchants"]
    assert bullet_problems("Built REST APIs in Django for 2k merchants", evidence) == []
    assert bullet_problems("Built Django APIs, cutting costs 30% with Kafka", evidence) == [
        '"30%" isn\'t in the evidence it cites.',
        '"Kafka" isn\'t in the evidence it cites.',
    ]
    assert bullet_problems("Built APIs", []) == ["It doesn't cite any of your evidence."]
    # The user's own spelling backs the name; "go live" in it doesn't.
    assert bullet_problems("Built Go APIs", ["Built apis in go for 3 teams"]) == []
    assert bullet_problems("Built Go APIs", ["Helped 3 teams go live with APIs"]) == [
        '"Go" isn\'t in the evidence it cites.'
    ]


def test_unsupported_skills_are_the_ones_nothing_backs() -> None:
    known = ["Python", "postgres"]
    evidence = ["Deployed the service with Docker on AWS", "Wrote Terraform-free scripts"]
    skills = ["Python", "PostgreSQL", "Docker", "Amazon Web Services", "Kafka", "Haskell", ""]
    assert unsupported_skills(skills, known, evidence) == ["Kafka", "Haskell"]
    # An unknown term counts when the evidence names it as a whole word.
    assert unsupported_skills(["Elixir"], [], ["Rewrote the queue in Elixir."]) == []
    assert unsupported_skills(["Elixir"], [], ["Elixirs are drinks"]) == ["Elixir"]


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Built a ledger", True),
        ("Cut latency", True),
        ("Architected the queue", True),  # any word ending in -ed
        ("Co-founded the club", True),
        ("Re-architected the queue", True),
        ("Oversaw four interns", True),
        ("Full-stack developer", False),
        ("Responsible for the queue", False),
        ("I built a ledger", False),
        ("", False),
    ],
)
def test_bullets_start_with_an_action_verb(text: str, ok: bool) -> None:
    assert starts_with_action_verb(text) is ok


def _proven(row_id: str, text: str, evidence: list[str], skills: list[str]) -> dict[str, Any]:
    return {"id": row_id, "text": text, "evidence_ids": evidence, "skills": skills}


def test_critic_passes_a_clean_resume() -> None:
    found = critique(
        content(),
        [_proven("r1", "Django APIs", [E["e1"]], ["Django"])],
        {E["e1"], E["e4"]},
    )
    assert found == {
        "coverage": 1.0,
        "proven_musts": 1,
        "missing": [],
        "budget": [],
        "style": [],
        "passed": True,
    }


def test_critic_finds_a_proven_must_left_out_and_how_to_fix_it() -> None:
    musts = [
        _proven("r1", "Django APIs", [E["e1"]], ["Django"]),
        _proven("r2", "Index tuning in PostgreSQL", [E["e2"], E["e6"]], ["PostgreSQL"]),
    ]
    found = critique(content(skills=["Python"]), musts, {E["e1"], E["e2"], E["e4"]})
    # r1 is covered by the cited bullet; r2 by neither citation nor term.
    assert found["missing"] == [
        {"id": "r2", "text": "Index tuning in PostgreSQL", "evidence_ids": [E["e2"]]}
    ]
    assert found["coverage"] == 0.5 and found["passed"] is False


def test_critic_lets_an_unfixable_gap_pass() -> None:
    # Proven only by a skills line, which no bullet can cite: nothing to redraft.
    musts = [_proven("r1", "Kubernetes", [E["e6"]], ["Kubernetes"])]
    found = critique(content(), musts, {E["e1"], E["e4"]})
    assert found["coverage"] == 0.0 and found["missing"][0]["evidence_ids"] == []
    assert found["passed"] is True


def test_critic_enforces_the_bullet_budget() -> None:
    many = [bullet(f"b{n}", f"Built feature number {n} of the ledger", "e1") for n in range(9)]
    found = critique(content(experience=many), [], set())
    assert found["budget"] == ["9 bullets under Backend Engineering Intern; keep at most 8."]
    doc = content()
    projects = doc["sections"][1]["items"]
    projects.extend(dict(projects[0], name=f"P{n}") for n in range(8))
    assert critique(doc, [], set())["budget"] == ["9 projects; keep at most 8."]


@pytest.mark.parametrize(
    ("text", "first_person"),
    [
        ("Cut disk I/O by 30%", False),
        ("Wrote an async I/O layer", False),
        ("Cut latency, which I measured", True),
        ("Led my team", True),
        ("My role was to build the API", True),
        ("Built the API. We shipped it in May", True),
        ("Completed Phase I of the clinical tool", False),
        ("Taught Physics I to 40 students", False),
        ("Modelled an I-beam under load", False),
        ("Shipped the My Notes app", False),  # a name
    ],
)
def test_a_numeral_or_a_name_is_not_the_first_person(text: str, first_person: bool) -> None:
    resume = content(experience=[bullet("b1", text, "e1")])
    problems = [s["problem"] for s in critique(resume, [], set())["style"]]
    assert ("Uses the first person." in problems) is first_person


def test_critic_flags_style_problems_per_bullet() -> None:
    lines = [
        bullet("b1", "Responsible for REST APIs in Django", "e1"),
        bullet("b2", "I built REST APIs in Django for merchants", "e1"),
        bullet("b3", "Built " + "very " * 40 + "fast APIs", "e1"),
        bullet("b4", "Built REST APIs in Django for merchants", "e1"),
    ]
    found = critique(content(experience=lines), [], set())
    assert found["style"] == [
        {"bullet": "b1", "problem": "Doesn't start with an action verb."},
        {"bullet": "b2", "problem": "Doesn't start with an action verb."},
        {"bullet": "b2", "problem": "Uses the first person."},
        {"bullet": "b3", "problem": "Longer than 180 characters."},
        {"bullet": "b4", "problem": "Repeats b2."},
    ]
    assert found["passed"] is False
