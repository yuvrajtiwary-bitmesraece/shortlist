# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Vercel (Production and Preview). Every value comes from Vercel's environment variables."""

import os

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import (
    AI_JWT_SECRET,
    ALLOWED_HOSTS,
    CSRF_TRUSTED_ORIGINS,
    FIELD_ENCRYPTION_KEYS,
    SECRET_KEY,
    SOCIALACCOUNT_PROVIDERS,
)

DEBUG = False

# Vercel terminates TLS and redirects HTTP to HTTPS at the edge.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 60 * 60 * 24 * 365
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# Vercel sets these per deployment (preview URLs change on every push).
for _var in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
    if _host := os.environ.get(_var):
        ALLOWED_HOSTS.append(_host)
        CSRF_TRUSTED_ORIGINS.append(f"https://{_host}")

_google = SOCIALACCOUNT_PROVIDERS["google"]["APPS"][0]
_required = {
    "DJANGO_SECRET_KEY": SECRET_KEY,
    "AI_JWT_SECRET": AI_JWT_SECRET,
    "FIELD_ENCRYPTION_KEYS": FIELD_ENCRYPTION_KEYS,
    "DATABASE_URL": os.environ.get("DATABASE_URL", ""),
    "GOOGLE_OAUTH_CLIENT_ID": _google["client_id"],
    "GOOGLE_OAUTH_CLIENT_SECRET": _google["secret"],
}
if _missing := [name for name, value in _required.items() if not value]:
    raise ImproperlyConfigured(f"Missing environment variables: {', '.join(_missing)}")
if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be at least 50 characters.")
if len(AI_JWT_SECRET.encode()) < 32:
    raise ImproperlyConfigured("AI_JWT_SECRET must be at least 32 bytes.")
