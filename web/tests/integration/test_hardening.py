# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Supabase role revocation and database rate-limit counters. Needs Postgres (CI)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.management import call_command
from django.db import connection

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.common.supabase import REVOKE_API_ROLES_SQL

pytestmark = pytest.mark.django_db


def _can(role: str, table: str, privilege: str = "SELECT") -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT has_table_privilege(%s, %s, %s)", [role, table, privilege])
        (allowed,) = cursor.fetchone()
    return bool(allowed)


def test_revoke_removes_api_role_access_now_and_for_future_tables() -> None:
    """Simulate Supabase's grants (inside the test transaction, rolled back after)."""
    with connection.cursor() as cursor:
        for role in ("anon", "authenticated"):
            cursor.execute(f"""DO $$ BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')
                THEN CREATE ROLE {role} NOLOGIN; END IF; END $$""")  # noqa: S608 (constants)
            cursor.execute(f"GRANT SELECT, INSERT ON evidence_items TO {role}")
            cursor.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {role}"
            )
        assert _can("anon", "evidence_items")

        cursor.execute(REVOKE_API_ROLES_SQL)
        cursor.execute("CREATE TABLE later_table (id int)")

    for role in ("anon", "authenticated"):
        assert not _can(role, "evidence_items")
        assert not _can(role, "evidence_items", "INSERT")
        assert not _can(role, "later_table")  # default privileges were revoked too


def test_revoke_is_a_no_op_without_the_roles() -> None:
    with connection.cursor() as cursor:
        cursor.execute(REVOKE_API_ROLES_SQL)  # plain Postgres: must not fail


def test_rate_limit_counts_per_user_and_window() -> None:
    alice = User.objects.create_user("alice@example.com")
    bob = User.objects.create_user("bob@example.com")
    now = datetime(2026, 12, 6, 10, tzinfo=UTC)
    results = [ratelimit.hit(alice, ratelimit.RESUME_UPLOADS, now) for _ in range(11)]
    assert results == [True] * 10 + [False]
    assert ratelimit.hit(bob, ratelimit.RESUME_UPLOADS, now)  # counted separately
    tomorrow = now + timedelta(days=1)
    assert ratelimit.hit(alice, ratelimit.RESUME_UPLOADS, tomorrow)  # a new window


def test_admins_are_neither_counted_nor_limited() -> None:
    admin = User.objects.create_user("admin@example.com", is_staff=True)
    now = datetime(2026, 12, 6, 10, tzinfo=UTC)
    assert all(ratelimit.hit(admin, ratelimit.RESUME_UPLOADS, now) for _ in range(25))
    ratelimit.refund(admin, ratelimit.RESUME_UPLOADS, now)
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM rate_counters WHERE user_id = %s", [admin.pk])
        assert cursor.fetchone() == (0,)


def test_system_checks_pass() -> None:
    """Some checks (GeneratedField, contrib.postgres fields) need the database."""
    call_command("check", "--fail-level", "ERROR")
