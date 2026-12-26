# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Settings shared by every environment.

Values come from environment variables (Vercel) or, for local development only,
from web/.env (read in local.py). web/.env.example lists every variable.
"""

import sys
from pathlib import Path
from typing import Any

import environ
from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# --- Core ---
SECRET_KEY = env.str("DJANGO_SECRET_KEY", default="")
DEBUG = False
ALLOWED_HOSTS: list[str] = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

WEB_BASE_URL = env.str("WEB_BASE_URL", default="http://localhost:8000").rstrip("/")
AI_BASE_URL = env.str("AI_BASE_URL", default="http://localhost:8001").rstrip("/")
CSRF_TRUSTED_ORIGINS = [WEB_BASE_URL]

# Short git SHA of this deployment (Vercel sets VERCEL_GIT_COMMIT_SHA).
GIT_SHA = env.str("VERCEL_GIT_COMMIT_SHA", default="local")[:12]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",  # ArrayField, full-text search, GIN/HNSW index checks
    "django_htmx",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "shortlist.common",
    "shortlist.accounts",
    "shortlist.ops",
    "shortlist.profiles",
    "shortlist.jobs",
    "shortlist.runs",
    "shortlist.resumes",
    "shortlist.outreach",
    "shortlist.keys",
    "shortlist.referrers",
    "shortlist.emails",
    "shortlist.tracker",
    "shortlist.tasks",
    "shortlist.privacy",
    "shortlist.integrations.earlybird",
]

MIDDLEWARE = [
    # First, so every log line of the request (the timing one too) carries its id.
    "shortlist.ops.observability.RequestIdMiddleware",
    # Next, so its total covers every other middleware.
    "shortlist.ops.middleware.ServerTimingMiddleware",
    # Rows read once per request (shortlist/common/request_cache.py).
    "shortlist.common.request_cache.RequestCacheMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "shortlist.ops.middleware.PermissionsPolicyMiddleware",
    "shortlist.ops.middleware.SpeculationRulesMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # After authentication: the demo account is read-only (shortlist/accounts/demo.py).
    "shortlist.accounts.middleware.DemoMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    # After HtmxMiddleware: a signed-out HTMX request goes to sign in as a whole page.
    "shortlist.ops.middleware.HtmxLoginRedirectMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "shortlist.tracker.context.unread",
                "shortlist.accounts.context.demo_flags",
                "shortlist.accounts.context.nav",
                "shortlist.accounts.context.wake_ai",
            ],
        },
    },
]

# --- Database (Supabase Postgres through the Supavisor pooler) ---
# Runtime uses the transaction pooler (port 6543). `manage.py migrate` uses the
# session pooler (port 5432) when DATABASE_URL_MIGRATIONS is set, because schema
# changes need a real session (locks, SET statements).
_DB_URL_VAR = "DATABASE_URL"
if len(sys.argv) > 1 and sys.argv[1] == "migrate" and env.str("DATABASE_URL_MIGRATIONS", ""):
    _DB_URL_VAR = "DATABASE_URL_MIGRATIONS"

DATABASES = {
    "default": env.db_url(
        _DB_URL_VAR, default="postgres://postgres:postgres@localhost:5432/shortlist"
    )
}
DATABASES["default"].update(
    {
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        # The transaction pooler can hand each statement to a different server
        # connection, so server-side cursors and prepared statements can't work.
        "DISABLE_SERVER_SIDE_CURSORS": True,
    }
)
DATABASES["default"].setdefault("OPTIONS", {}).update(
    {
        "prepare_threshold": None,  # psycopg 3: never prepare statements
        "connect_timeout": 10,  # fail fast instead of hanging a serverless function
        "sslmode": env.str("DATABASE_SSLMODE", default="require"),
    }
)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Users and sign-in (Google only, via django-allauth) ---
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "onboarding"  # the next setup step; once set up, Jobs
ACCOUNT_LOGOUT_REDIRECT_URL = "home"

SOCIALACCOUNT_ADAPTER = "shortlist.accounts.adapters.SocialAccountAdapter"
SOCIALACCOUNT_ONLY = True  # no passwords, no email sign-up, no password reset
ACCOUNT_EMAIL_VERIFICATION = "none"  # required by SOCIALACCOUNT_ONLY; Google verifies emails
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_LOGOUT_ON_GET = False  # signing out needs a POST, so a link can't sign you out
ACCOUNT_SESSION_REMEMBER = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_LOGIN_ON_GET = False  # signing in starts with a CSRF-protected POST
SOCIALACCOUNT_STORE_TOKENS = False  # we never call Google APIs on the user's behalf
SOCIALACCOUNT_PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {
        "APPS": [
            {
                "client_id": env.str("GOOGLE_OAUTH_CLIENT_ID", default=""),
                "secret": env.str("GOOGLE_OAUTH_CLIENT_SECRET", default=""),
                "key": "",
            }
        ],
        # Basic scopes only: they need no Google verification. Never add Gmail scopes.
        "SCOPE": ["openid", "email", "profile"],
        "AUTH_PARAMS": {"prompt": "select_account"},
        "OAUTH_PKCE_ENABLED": True,
    }
}

# Accounts with these emails become staff (Django admin) and use owner billing.
ADMIN_EMAILS: frozenset[str] = frozenset(
    e.strip().lower() for e in env.list("ADMIN_EMAILS", default=[]) if e.strip()
)

# --- Sessions and cookies ---
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # 30 days
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "shortlist.common.views.csrf_failure"  # says what to do, not a bare 403

# --- Security headers ---
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Content Security Policy (Django's built-in CSP). No inline scripts anywhere.
SECURE_CSP: dict[str, list[str]] = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "font-src": [CSP.SELF],
    # The browser streams run progress straight from the AI service.
    "connect-src": [CSP.SELF, AI_BASE_URL],
    # The sign-in form posts to us, then redirects to Google; browsers apply
    # form-action to that redirect too.
    "form-action": [CSP.SELF, "https://accounts.google.com"],
    "frame-ancestors": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "object-src": [CSP.NONE],
}

# --- Shared with the AI service ---
AI_JWT_SECRET = env.str("AI_JWT_SECRET", default="")
# People search on Shortlist's own key (delta 2026-12-08). Empty: the card asks for the
# user's own Exa key and shows the free LinkedIn links. The budget keeps spend inside
# Exa's free $10 a month; the key is a secret, like the others.
EXA_API_KEY = env.str("EXA_API_KEY", default="")
EXA_MONTHLY_BUDGET_USD = env.float("EXA_MONTHLY_BUDGET_USD", default=9.0)
# Fernet keys, comma-separated; the first one encrypts (phone numbers, users' API keys).
FIELD_ENCRYPTION_KEYS = env.str("FIELD_ENCRYPTION_KEYS", default="")

# --- PDF storage: Supabase Storage through its S3 API (private bucket) ---
# Server-side only: these keys bypass row-level security. Unset, downloads say so.
STORAGE_S3_ENDPOINT = env.str("STORAGE_S3_ENDPOINT", default="")
STORAGE_S3_REGION = env.str("STORAGE_S3_REGION", default="")
STORAGE_S3_ACCESS_KEY_ID = env.str("STORAGE_S3_ACCESS_KEY_ID", default="")
STORAGE_S3_SECRET_ACCESS_KEY = env.str("STORAGE_S3_SECRET_ACCESS_KEY", default="")
STORAGE_BUCKET = env.str("STORAGE_BUCKET", default="pdfs")

# --- Background work: Django Tasks on QStash (spec 3.13) ---
# immediate: run in the request (local development, tests). qstash: through QStash.
TASKS_BACKEND = env.str("TASKS_BACKEND", default="immediate")
TASKS = {
    "default": {
        "BACKEND": (
            "shortlist.tasks.backends.QStashBackend"
            if TASKS_BACKEND == "qstash"
            else "django.tasks.backends.immediate.ImmediateBackend"
        )
    }
}
QSTASH_URL = env.str("QSTASH_URL", default="")
QSTASH_TOKEN = env.str("QSTASH_TOKEN", default="")
QSTASH_CURRENT_SIGNING_KEY = env.str("QSTASH_CURRENT_SIGNING_KEY", default="")
QSTASH_NEXT_SIGNING_KEY = env.str("QSTASH_NEXT_SIGNING_KEY", default="")
QSTASH_DAILY_BUDGET = env.int("QSTASH_DAILY_BUDGET", default=250)
# Vercel Cron (web/vercel.json "crons") sends it as `Authorization: Bearer …` to
# /internal/cron/<name>: the daily schedules for a site without QStash. Unset: refused.
CRON_SECRET = env.str("CRON_SECRET", default="")

# --- Reminders (tracker/reminders.py): browser notifications and email ---
# Web Push's own key pair (VAPID, RFC 8292): the private key as base64url (32 bytes).
# No account anywhere; unset, notifications are off.
VAPID_PRIVATE_KEY = env.str("VAPID_PRIVATE_KEY", default="")
# A Gmail account made for Shortlist and its app password (Google Account → Security →
# App passwords). Unset, reminder emails are off. Gmail lets a personal account send
# about 500 a day; the daily pass stops below that.
REMINDER_EMAIL_ADDRESS = env.str("REMINDER_EMAIL_ADDRESS", default="")
REMINDER_EMAIL_APP_PASSWORD = env.str("REMINDER_EMAIL_APP_PASSWORD", default="")
REMINDER_EMAIL_BACKEND = env.str(
    "REMINDER_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)
REMINDER_EMAILS_PER_DAY = env.int("REMINDER_EMAILS_PER_DAY", default=400)

# --- EarlyBird (spec 3.14, 5): everything stays hidden and idle unless enabled ---
EARLYBIRD_ENABLED = env.bool("EARLYBIRD_ENABLED", default=False)
EARLYBIRD_BASE_URL = env.str("EARLYBIRD_BASE_URL", default="").rstrip("/")
EARLYBIRD_SHARED_SECRET = env.str("EARLYBIRD_SHARED_SECRET", default="")
EARLYBIRD_BOT_USERNAME = env.str("EARLYBIRD_BOT_USERNAME", default="").lstrip("@")

# AI Mock Interview handoff (spec 3.15): the button is hidden while this is empty.
PREP_LINK_TEMPLATE = env.str("PREP_LINK_TEMPLATE", default="")
# The same names and meanings as EarlyBird's own (its KafkaClients): SSL with PEM text
# (Aiven's default), SASL_SSL, or PLAINTEXT for a test broker.
KAFKA_BOOTSTRAP_SERVERS = env.str("KAFKA_BOOTSTRAP_SERVERS", default="")
KAFKA_SECURITY_PROTOCOL = env.str("KAFKA_SECURITY_PROTOCOL", default="") or "SSL"
KAFKA_SSL_CA_PEM = env.str("KAFKA_SSL_CA_PEM", default="")
KAFKA_SSL_CERT_PEM = env.str("KAFKA_SSL_CERT_PEM", default="")
KAFKA_SSL_KEY_PEM = env.str("KAFKA_SSL_KEY_PEM", default="")
KAFKA_SASL_MECHANISM = env.str("KAFKA_SASL_MECHANISM", default="") or "SCRAM-SHA-256"
KAFKA_SASL_USERNAME = env.str("KAFKA_SASL_USERNAME", default="")
KAFKA_SASL_PASSWORD = env.str("KAFKA_SASL_PASSWORD", default="")
KAFKA_TOPIC_PREFIX = env.str("KAFKA_TOPIC_PREFIX", default="") or "eb."
KAFKA_GROUP_ID = env.str("KAFKA_GROUP_ID", default="") or "shortlist"

# --- Profiles ---
GITHUB_TOKEN = env.str("GITHUB_TOKEN", default="")  # fine-grained, public repos, read-only
TRIAL_RUNS_PER_USER = env.int("TRIAL_RUNS_PER_USER", default=2)
# Shortlist's own Gemini key, per Pacific day (spec 3.12). The AI service enforces these
# (same values there); web shows what's left.
APP_DAILY_LLM_BUDGET = env.int("APP_DAILY_LLM_BUDGET", default=400)
APP_DAILY_EMBED_BUDGET = env.int("APP_DAILY_EMBED_BUDGET", default=800)
APP_MAX_CONCURRENT_RUNS = env.int("APP_MAX_CONCURRENT_RUNS", default=2)
# Resume PDFs are at most 3 MB; keep uploads in memory (never written to disk).
FILE_UPLOAD_MAX_MEMORY_SIZE = 4 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 4 * 1024 * 1024
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]

# --- Internationalization: stored in UTC, shown in IST ---
LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = False
USE_TZ = True

# --- Static files (Vercel runs collectstatic and serves STATIC_ROOT from its CDN) ---
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# `{% static %}` URLs carry the commit, so vercel.json can let browsers keep them a year.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "shortlist.common.static.VersionedStaticFilesStorage"},
}

# --- Logging: JSON lines with the request id (shortlist/ops/observability.py) ---
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "shortlist.ops.observability.json_formatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "shortlist": {"handlers": ["console"], "level": "INFO", "propagate": False},
        # httpx logs each request's URL at INFO, and some URLs carry a person's or a
        # company's name. Keep it quiet even if the root level is lowered.
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
}

# --- Demo: "Try the demo" signs visitors in as a read-only sample account ---
DEMO_ENABLED = env.bool("DEMO_ENABLED", default=True)

# --- Errors: Sentry, only with SENTRY_DSN set (no personal data: observability.py) ---
SENTRY_DSN = env.str("SENTRY_DSN", default="")
SENTRY_ENVIRONMENT = env.str("SENTRY_ENVIRONMENT", default="local")
if SENTRY_DSN:
    from shortlist.ops.observability import init_sentry

    init_sentry(SENTRY_DSN, release=GIT_SHA, environment=SENTRY_ENVIRONMENT)
