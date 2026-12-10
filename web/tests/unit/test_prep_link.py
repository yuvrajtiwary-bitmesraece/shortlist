# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The "Practice for this interview ↗" link (spec 3.15): EarlyBird's template filled the
way EarlyBird fills it, plus the fit check's gaps and `source=shortlist`."""

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import override_settings

from shortlist.jobs import prep
from shortlist.jobs.models import Job
from shortlist.runs.models import FitReport

# EarlyBird's default PREP_LINK_TEMPLATE (its PrepLink and application.yml).
EARLYBIRD = (
    "https://ai-mock-interview-dev2.vercel.app/dashboard/new?type=technical"
    "&role={title}&company={company}&skills={skills}"
)
PARSED: dict[str, Any] = {
    "must_have": [
        {"text": "3+ years of Java", "skills": ["Java"]},
        {"text": "Kafka and PostgreSQL in production", "skills": ["Kafka", "PostgreSQL"]},
        {"text": "A degree in computer science", "skills": []},
    ],
    "nice_to_have": [{"text": "Docker", "skills": ["Docker", "java"]}],
}


def job(**fields: Any) -> Job:
    values = {"title": "Backend Engineer", "company": "ExampleCorp", "parsed": PARSED}
    return Job(**{**values, **fields})


def report(*rows: tuple[str, str, str, str]) -> FitReport:
    return FitReport(
        score=50,
        requirements=[
            {"id": rid, "kind": kind, "text": text, "status": status, "evidence_ids": []}
            for rid, kind, text, status in rows
        ],
    )


def query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


@override_settings(PREP_LINK_TEMPLATE=EARLYBIRD)
def test_the_link_fills_earlybirds_template_and_says_where_it_came_from() -> None:
    url = prep.link(job(title="Backend Engineer (Java) & Payments"), None)
    assert url == (
        "https://ai-mock-interview-dev2.vercel.app/dashboard/new?type=technical"
        "&role=Backend+Engineer+%28Java%29+%26+Payments&company=ExampleCorp"
        "&skills=Java%2CKafka%2CPostgreSQL%2CDocker&source=shortlist"
    )
    assert query(url) == {
        "type": ["technical"],
        "role": ["Backend Engineer (Java) & Payments"],
        "company": ["ExampleCorp"],
        "skills": ["Java,Kafka,PostgreSQL,Docker"],  # must-haves first, "java" only once
        "source": ["shortlist"],
    }


@pytest.mark.parametrize("template", ["", "   ", "javascript:alert(1)//{title}"])
def test_no_template_no_link(template: str) -> None:
    with override_settings(PREP_LINK_TEMPLATE=template):
        assert prep.link(job(), None) == ""
        assert prep.context(job(), None, interview=True) == {"practice": None}


@override_settings(PREP_LINK_TEMPLATE=EARLYBIRD)
def test_gaps_are_whats_missing_then_partial_and_never_whats_proven() -> None:
    fit = report(
        ("r1", "must", "3+ years of Java", "proven"),
        ("r2", "must", "Kafka and PostgreSQL in production", "partial"),
        ("r3", "must", "A degree in computer science", "missing"),  # no skills to practise
        ("r4", "nice", "Docker", "missing"),
    )
    assert prep.gaps_for(job(), fit) == ["Docker", "Kafka", "PostgreSQL"]  # not "java": proven
    assert query(prep.link(job(), fit))["gaps"] == ["Docker,Kafka,PostgreSQL"]


@override_settings(PREP_LINK_TEMPLATE=EARLYBIRD)
def test_a_report_on_requirements_that_changed_gives_no_gaps() -> None:
    fit = report(("r2", "must", "Something the job no longer asks for", "missing"))
    assert prep.gaps_for(job(), fit) == []
    assert "gaps" not in query(prep.link(job(), fit))


def test_at_most_8_skills_and_5_gaps_each_one_short_and_without_commas() -> None:
    many = {
        "must_have": [
            {"text": f"Requirement {n}", "skills": [f"Skill {n}", "CI/CD, GitHub Actions"]}
            for n in range(12)
        ]
    }
    big = job(parsed=many)
    skills = prep.skills_for(big)
    assert len(skills) == 8 and skills[1] == "CI/CD GitHub Actions"
    assert all("," not in s and len(s) <= prep.MAX_ITEM for s in skills)
    fit = report(*((f"r{n + 1}", "must", f"Requirement {n}", "missing") for n in range(12)))
    assert len(prep.gaps_for(big, fit)) == 5


def test_a_long_title_is_cut_to_ai_mock_interviews_limit() -> None:
    with override_settings(PREP_LINK_TEMPLATE=EARLYBIRD):
        role = query(prep.link(job(title="Engineer " * 40, parsed={}), None))["role"][0]
    assert len(role) <= prep.MAX_TEXT and role.startswith("Engineer Engineer")


def test_a_template_with_its_own_gaps_and_source_is_left_as_written() -> None:
    template = "https://mock.example/start?r={title}&g={gaps}&source=earlybird"
    fit = report(("r4", "nice", "Docker", "missing"))
    with override_settings(PREP_LINK_TEMPLATE=template):
        url = prep.link(job(), fit)
    assert query(url) == {"r": ["Backend Engineer"], "g": ["Docker,java"], "source": ["earlybird"]}


def test_a_template_without_a_query_gets_one() -> None:
    with override_settings(PREP_LINK_TEMPLATE="https://mock.example/practice/{title}"):
        assert prep.link(job(parsed={}), None) == (
            "https://mock.example/practice/Backend+Engineer?source=shortlist"
        )


def test_a_job_not_parsed_yet_still_gets_its_title_and_company() -> None:
    with override_settings(PREP_LINK_TEMPLATE=EARLYBIRD):
        params = query(prep.link(job(parsed=None), None))
    assert params["role"] == ["Backend Engineer"] and params["company"] == ["ExampleCorp"]
    assert "skills" not in params  # empty values drop out of parse_qs
