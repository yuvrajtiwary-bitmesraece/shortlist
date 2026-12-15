# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Seeded false claims: how many made-up details the deterministic checks catch.

Every resume line of the evals' made-up candidates is cited as its own evidence, then one
false detail at a time is put into it. No model and no network, so this runs on every
commit. `pytest -s` prints the counts.

What it doesn't show:
- Technologies that aren't in skills_aliases.yaml. Code only knows the names listed there:
  of 60 others, written down before the first run, it caught 10 (2026-12-15).
- Inflated wording ("Led a team that…"). No number or tool changes, so code can't see it.
The model check on reworded lines and the user's own review are there for both.
"""

import re
from collections.abc import Iterator

import pytest

from evals.dataset import load
from shortlist_ai.verify.checks import bullet_problems
from shortlist_ai.verify.terms import canonical_term, terms_in

# Popular technologies, written down before looking at skills_aliases.yaml. The first run
# (2026-12-15) caught 71 of these 82 on every line; the other 11 were then added there.
TECHNOLOGIES = (  # noqa: SIM905 (a list would be 82 lines)
    "Python|Java|JavaScript|TypeScript|C++|C#|Go|Rust|Kotlin|Swift|PHP|Ruby|Scala|Perl|MATLAB|Dart|"
    "React|Angular|Vue|Svelte|Next.js|Node.js|Express|Django|Flask|FastAPI|Spring Boot|Laravel|"
    "Rails|ASP.NET|jQuery|Bootstrap|PostgreSQL|MySQL|MongoDB|Redis|SQLite|Oracle|Cassandra|"
    "DynamoDB|Elasticsearch|Snowflake|BigQuery|Neo4j|Firebase|AWS|Azure|GCP|Docker|Kubernetes|"
    "Terraform|Ansible|Jenkins|Helm|Prometheus|Grafana|Datadog|Nginx|Heroku|Vercel|TensorFlow|"
    "PyTorch|Keras|scikit-learn|Pandas|NumPy|Spark|Hadoop|Airflow|dbt|Kafka|RabbitMQ|GraphQL|gRPC|"
    "LangChain|OpenCV|Tableau|Figma|Selenium|Cypress|Playwright|Jest"
).split("|")

LINES = [
    evidence["text"]
    for persona in load().personas.values()
    for evidence in persona.evidence
    if evidence["entry_id"]  # a resume line, not the skills or achievements
]
# A digit that's part of a name ("p95", "EC2") isn't an amount, and isn't checked as one.
_AMOUNT = re.compile(r"(?<![A-Za-z0-9.])\d[\d,]*(?:\.\d+)?")


def _changed_amounts() -> Iterator[tuple[str, str]]:
    for line in LINES:
        for match in _AMOUNT.finditer(line):
            raw = match.group().replace(",", "")
            false = f"{float(raw) * 3 + 1:.1f}" if "." in raw else str(int(raw) * 3 + 1)
            yield line, line[: match.start()] + false + line[match.end() :]


def _respelled() -> Iterator[tuple[str, str]]:
    pairs = (("PostgreSQL", "Postgres"), ("Node.js", "NodeJS"), ("JavaScript", "JS"))
    for line in LINES:
        yield from ((line, line.replace(a, b)) for a, b in pairs if a in line)
        if re.search(r"\d,000\b", line):
            yield line, re.sub(r"(\d),000\b", r"\1k", line)


def test_there_is_enough_to_measure() -> None:
    assert len(LINES) >= 30
    assert len(TECHNOLOGIES) == len(set(TECHNOLOGIES)) == 82


def test_a_users_own_lines_are_never_flagged() -> None:
    assert [line for line in LINES if bullet_problems(line, [line])] == []


def test_the_same_fact_spelled_another_way_is_never_flagged() -> None:
    respelled = list(_respelled())
    assert respelled
    assert [new for line, new in respelled if bullet_problems(new, [line])] == []


def test_every_changed_amount_is_caught() -> None:
    changed = list(_changed_amounts())
    missed = [new for line, new in changed if not bullet_problems(new, [line])]
    print(f"changed amounts caught: {len(changed) - len(missed)} of {len(changed)}")
    assert len(changed) >= 30
    assert missed == []


@pytest.mark.parametrize("name", TECHNOLOGIES)
def test_an_added_technology_is_caught_on_every_line(name: str) -> None:
    canonical = canonical_term(name)
    lines = [
        line
        for line in LINES
        if name.casefold() not in line.casefold() and canonical not in terms_in(line)
    ]
    assert lines
    assert [line for line in lines if not bullet_problems(f"{line}, using {name}", [line])] == []
