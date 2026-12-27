# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Performance (spec 3.17): list pages run the same number of queries for 1 row or many,
and the inbox and applications queries can use their indexes. Uses the demo's sample data
under an ordinary account. Needs Postgres (CI); the EXPLAIN plans go to the CI summary."""

import os
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from shortlist.accounts import demo
from shortlist.accounts.models import User
from shortlist.jobs.models import Job, UserJob
from shortlist.tracker.models import Application, Notification

pytestmark = pytest.mark.django_db

PAGES = ["/jobs/", "/applications", "/notifications", "/stats"]
MAX_QUERIES = 20  # a ceiling per page, whatever the number of rows


@pytest.fixture
def sample(client: Client) -> User:
    """The demo's jobs, runs and applications, owned by an ordinary account (so the demo's
    read-only middleware isn't in the way)."""
    user = demo.build(timezone.now())
    User.objects.filter(pk=user.pk).update(email="perf.sample@example.com")
    user.refresh_from_db()
    client.force_login(user)
    return user


def queries(client: Client, path: str) -> int:
    with CaptureQueriesContext(connection) as captured:
        assert client.get(path).status_code == 200, path
    return len(captured.captured_queries)


@pytest.mark.parametrize("path", PAGES)
def test_list_pages_dont_grow_with_rows(client: Client, sample: User, path: str) -> None:
    # All waiting on a follow-up: each needs to know who it would go to.
    Application.objects.filter(user=sample).update(
        status="applied",
        channels=["email", "referral"],
        next_action="followup2",
        next_action_at=timezone.now(),
    )
    queries(client, path)  # warm: one-off lookups (session, caches) don't count
    many = queries(client, path)
    assert many <= MAX_QUERIES, f"{path}: {many} queries"

    keep_job = UserJob.objects.filter(user=sample).order_by("created_at").first()
    assert keep_job is not None
    UserJob.objects.filter(user=sample).exclude(pk=keep_job.pk).delete()
    first = Application.objects.filter(user=sample).order_by("applied_at").first()
    assert first is not None
    Application.objects.filter(user=sample).exclude(pk=first.pk).delete()
    note = Notification.objects.filter(user=sample).first()
    assert note is not None
    Notification.objects.filter(user=sample).exclude(pk=note.pk).delete()

    assert queries(client, path) == many, path


def _plan(sql: str, params: Any, *, index_only: bool) -> str:
    with connection.cursor() as cursor:
        if index_only:  # the tables are tiny, so ask whether an index path exists at all
            cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS OFF, COSTS OFF) {sql}", params)
        lines = "\n".join(row[0] for row in cursor.fetchall())
        if index_only:
            cursor.execute("SET LOCAL enable_seqscan = on")
    return lines


def _report(title: str, plan: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"### {title}\n\n```\n{plan}\n```\n\n")


def test_inbox_and_applications_use_their_indexes(sample: User) -> None:
    inbox = UserJob.objects.filter(user=sample).order_by("-created_at")[:100]
    applications = Application.objects.filter(user=sample).order_by("-applied_at")[:200]
    for title, queryset, index in (
        ("Jobs inbox", inbox, "user_jobs_inbox"),
        ("Applications list", applications, "applications_user_list"),
    ):
        sql, params = queryset.query.sql_with_params()
        default = _plan(sql, params, index_only=False)
        indexed = _plan(sql, params, index_only=True)
        _report(f"{title} (EXPLAIN ANALYZE, CI Postgres, demo data)", default)
        _report(f"{title} with sequential scans off", indexed)
        # The list's own index (no sort needed) or at least another index on user_id.
        assert index in indexed or "Index" in indexed, f"{title}: no index path\n{indexed}"


JOB_PAGE_QUERIES = 21  # was 24: the key row read four times, today's searches twice


def test_the_job_page_reads_little(client: Client, sample: User) -> None:
    """A job page with a fit report, an application and messages: each row is read once
    (common/request_cache). The list is in the message when it fails."""
    user_job = UserJob.objects.filter(user=sample).order_by("created_at").first()
    assert user_job is not None
    path = f"/jobs/{user_job.job_id}"
    client.get(path)  # warm
    with CaptureQueriesContext(connection) as captured:
        assert client.get(path).status_code == 200
    listing = "\n".join(
        f"{n}: {q['sql'][:220]}" for n, q in enumerate(captured.captured_queries, 1)
    )
    assert len(captured.captured_queries) <= JOB_PAGE_QUERIES, listing


@pytest.mark.parametrize("path", ["/jobs/", "/applications"])
def test_lists_leave_the_posts_in_the_database(client: Client, sample: User, path: str) -> None:
    """The lists show titles and companies, never the post (up to 12 KB) or what the
    parser read from it: with both columns filled, neither is read."""
    Job.objects.filter(title="").update(title="Backend Engineer")
    Job.objects.filter(company="").update(company="Northwind Labs")
    queries(client, path)  # warm
    with CaptureQueriesContext(connection) as captured:
        assert client.get(path).status_code == 200
    posts = [
        q["sql"]
        for q in captured.captured_queries
        if '"jobs"."parsed"' in q["sql"] or '"jobs"."description"' in q["sql"]
    ]
    assert not posts, posts
