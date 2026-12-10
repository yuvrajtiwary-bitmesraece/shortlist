# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tests: never reads web/.env, so tests can't touch real resources.

Database tests use TEST_DATABASE_URL (CI: a pgvector Postgres service container).
"""

from .base import *  # noqa: F403
from .base import DATABASES, env

SECRET_KEY = "test-secret-key-" + "x" * 50
AI_JWT_SECRET = "test-jwt-secret-at-least-32-bytes-long!!"  # noqa: S105 (test only)
ADMIN_EMAILS = frozenset({"admin@example.com"})
# Two fixed test-only Fernet keys (the first encrypts), so rotation can be tested.
FIELD_ENCRYPTION_KEYS = (
    "dGVzdC1vbmx5LWZlcm5ldC1rZXktMDAwMDAwMDAwMDA=,dGVzdC1vbmx5LWZlcm5ldC1rZXktMTExMTExMTExMTE="
)
AI_BASE_URL = "http://ai.test"
GITHUB_TOKEN = "test-github-token"  # noqa: S105 (test only; respx mocks GitHub)

DATABASES["default"] = env.db_url(
    "TEST_DATABASE_URL", default="postgres://postgres:postgres@localhost:5432/shortlist"
)
DATABASES["default"].update(
    {
        "CONN_MAX_AGE": 0,
        "DISABLE_SERVER_SIDE_CURSORS": True,
        "OPTIONS": {"prepare_threshold": None, "connect_timeout": 5},
    }
)

SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "APPS": [{"client_id": "test-client-id", "secret": "test-client-secret", "key": ""}],
        "SCOPE": ["openid", "email", "profile"],
        "AUTH_PARAMS": {"prompt": "select_account"},
        "OAUTH_PKCE_ENABLED": True,
    }
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # speed only

# Reminder emails stay in memory (django.core.mail.outbox); none leave the machine.
REMINDER_EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
REMINDER_EMAIL_ADDRESS = ""
REMINDER_EMAIL_APP_PASSWORD = ""
VAPID_PRIVATE_KEY = ""
