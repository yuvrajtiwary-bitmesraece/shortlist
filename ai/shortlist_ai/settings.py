# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""AI service settings: environment variables (Vercel), or ai/.env for local development.

ai/.env.example lists every variable. Empty variables count as unset, so a blank line
in .env falls back to the default instead of becoming an empty model id.
"""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    # Shared with the web service.
    ai_jwt_secret: SecretStr

    # CORS: the only browser origin allowed to call this service.
    web_origin: str = "http://localhost:8000"

    # Supabase transaction pooler (port 6543). Unset: endpoints that need it return 503.
    database_url: SecretStr | None = None
    database_sslmode: str | None = "require"
    # Supabase session pooler (port 5432): only the build step's setup_db uses it.
    database_url_migrations: SecretStr | None = None

    # Models (verified 2026-12-06, see docs/spec-deltas.md).
    llm_mode: Literal["real", "fake"] = "fake"
    gemini_api_key: SecretStr | None = None
    gemini_model_main: str = "gemini-3.5-flash-lite"
    gemini_model_fallback: str = "gemini-3.1-flash-lite"
    # Tried when the two above are overloaded: each model has its own capacity and its own
    # free limits (AI Studio, 2026-12-07: 5 requests a minute, 20 a day each). Each must
    # take thinking_level "minimal". Env: a JSON list; [] turns them off.
    gemini_models_spare: list[str] = ["gemini-3.6-flash", "gemini-3-flash-preview"]
    gemini_model_judge: str = "gemma-4-31b-it"
    gemini_embed_model: str = "gemini-embedding-2"
    embed_dim: int = 768

    run_segment_timeout_s: int = 150
    llm_call_timeout_s: int = 45
    # All attempts of one model call together, retries for Google's overloaded answers
    # included. Web waits 55 s for its synchronous calls, so this stays below that.
    llm_retry_budget_s: int = 45

    # Trials and Shortlist's daily budget on its own Gemini key (spec 3.12). Same values
    # as web's, which shows the same answer before the click.
    trial_runs_per_user: int = 2
    app_daily_llm_budget: int = 400
    app_daily_embed_budget: int = 800
    app_max_concurrent_runs: int = 2

    # Supabase Storage through its S3 API (private bucket). Unset: rendering a PDF fails
    # with a plain message.
    storage_s3_endpoint: str | None = None
    storage_s3_region: str | None = None
    storage_s3_access_key_id: str | None = None
    storage_s3_secret_access_key: SecretStr | None = None
    storage_bucket: str = "pdfs"

    # Shared with web: Fernet keys for the phone number on the PDF (first one encrypts).
    field_encryption_keys: SecretStr | None = None

    # Background runs (spec 3.13): QStash calls /internal/runs/{id}/execute and signs the
    # request for exactly the URL web published to, AI_BASE_URL + the path. Unset keys:
    # those endpoints refuse everything.
    ai_base_url: str = "http://localhost:8001"
    qstash_current_signing_key: SecretStr | None = None
    qstash_next_signing_key: SecretStr | None = None

    # Short git SHA of this deployment (Vercel sets VERCEL_GIT_COMMIT_SHA).
    git_sha: str = Field(default="local", validation_alias="VERCEL_GIT_COMMIT_SHA")

    # Langfuse tracing of runs (spec 3.18). Both keys unset: nothing is traced or sent.
    # LANGFUSE_HOST is the SDK's older name for the base URL and is still read.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = Field(
        default="https://cloud.langfuse.com",
        validation_alias=AliasChoices("LANGFUSE_BASE_URL", "LANGFUSE_HOST", "langfuse_base_url"),
    )

    # Sentry (spec 3.18). Unset: errors go to the logs only.
    sentry_dsn: SecretStr | None = None
    sentry_environment: str = "local"

    @property
    def tracing_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @field_validator("ai_jwt_secret")
    @classmethod
    def _secret_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode()) < 32:
            raise ValueError("AI_JWT_SECRET must be at least 32 bytes.")
        return value

    @field_validator("web_origin", "ai_base_url", "langfuse_base_url")
    @classmethod
    def _no_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("git_sha")
    @classmethod
    def _short_sha(cls, value: str) -> str:
        return value[:12]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # values come from the environment
