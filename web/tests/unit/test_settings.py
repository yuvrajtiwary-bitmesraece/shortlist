# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings

WEB = Path(__file__).resolve().parents[2]


def test_google_is_the_only_way_in() -> None:
    assert settings.SOCIALACCOUNT_ONLY is True
    assert settings.SOCIALACCOUNT_LOGIN_ON_GET is False
    assert settings.ACCOUNT_LOGOUT_ON_GET is False
    assert settings.SOCIALACCOUNT_STORE_TOKENS is False


def test_google_asks_for_basic_scopes_only() -> None:
    google = settings.SOCIALACCOUNT_PROVIDERS["google"]
    assert google["SCOPE"] == ["openid", "email", "profile"]
    assert google["OAUTH_PKCE_ENABLED"] is True


def test_sessions_last_30_days_and_cookies_are_locked_down() -> None:
    assert settings.SESSION_COOKIE_AGE == 30 * 24 * 60 * 60
    assert settings.SESSION_COOKIE_HTTPONLY is True
    assert settings.SESSION_COOKIE_SAMESITE == "Lax"


def test_csp_allows_no_inline_code() -> None:
    csp = settings.SECURE_CSP
    for directive, sources in csp.items():
        assert "'unsafe-inline'" not in sources, directive
        assert "'unsafe-eval'" not in sources, directive
    assert csp["frame-ancestors"] == ["'none'"]


def _run_settings(
    module: str, env: dict[str, str], code: str, argv: str = ""
) -> subprocess.CompletedProcess:
    """Import a settings module in a fresh interpreter with exactly this environment."""
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DJANGO_", "DATABASE_", "GOOGLE_", "AI_", "VERCEL_"))
    }
    clean_env.update(env)
    script = (
        f"import sys; sys.argv=['manage.py'{argv}]; "
        f"from config.settings import {module} as s; {code}"
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], cwd=WEB, env=clean_env, capture_output=True, text=True
    )


PROD_ENV = {
    "DJANGO_SECRET_KEY": "k" * 60,
    "AI_JWT_SECRET": "s" * 40,
    "FIELD_ENCRYPTION_KEYS": "dGVzdC1vbmx5LWZlcm5ldC1rZXktMDAwMDAwMDAwMDA=",
    "DATABASE_URL": "postgres://u:p@pooler.example.com:6543/postgres",
    "DATABASE_URL_MIGRATIONS": "postgres://u:p@pooler.example.com:5432/postgres",
    "GOOGLE_OAUTH_CLIENT_ID": "id",
    "GOOGLE_OAUTH_CLIENT_SECRET": "secret",
}


def test_prod_refuses_to_start_without_required_values() -> None:
    result = _run_settings("prod", {}, "print('loaded')")
    assert result.returncode != 0
    assert "Missing environment variables" in result.stderr
    assert "DJANGO_SECRET_KEY" in result.stderr
    assert "FIELD_ENCRYPTION_KEYS" in result.stderr


def test_prod_rejects_a_short_jwt_secret() -> None:
    result = _run_settings("prod", {**PROD_ENV, "AI_JWT_SECRET": "short"}, "print('loaded')")
    assert result.returncode != 0
    assert "AI_JWT_SECRET must be at least 32 bytes" in result.stderr


def test_prod_loads_and_trusts_vercel_hostnames() -> None:
    env = {**PROD_ENV, "VERCEL_URL": "shortlist-abc123.vercel.app"}
    result = _run_settings(
        "prod",
        env,
        "print(s.DEBUG, 'shortlist-abc123.vercel.app' in s.ALLOWED_HOSTS, s.SESSION_COOKIE_SECURE)",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "True", "True"]


def test_runtime_uses_the_transaction_pooler_without_prepared_statements() -> None:
    code = (
        "d=s.DATABASES['default']; "
        "print(d['PORT'], d['OPTIONS']['prepare_threshold'], d['DISABLE_SERVER_SIDE_CURSORS'])"
    )
    result = _run_settings("prod", PROD_ENV, code, argv=", 'runserver'")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["6543", "None", "True"]


def test_migrate_uses_the_session_pooler() -> None:
    result = _run_settings(
        "prod", PROD_ENV, "print(s.DATABASES['default']['PORT'])", argv=", 'migrate'"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "5432"
