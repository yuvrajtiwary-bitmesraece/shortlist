# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Supabase hardening (spec 7).

Supabase grants its API roles (`anon`, `authenticated`) access to new tables in `public`
so its Data API can serve them. Shortlist never uses that API, so a migration revokes
those grants on every existing table and, through default privileges, on every table
created later by the same role (the one running migrations). On plain Postgres (CI,
local) the roles don't exist and this does nothing.
"""

API_ROLES = ("anon", "authenticated")

REVOKE_API_ROLES_SQL = """
DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', api_role);
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I',
                api_role
            );
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I',
                api_role
            );
        END IF;
    END LOOP;
END
$$;
"""
