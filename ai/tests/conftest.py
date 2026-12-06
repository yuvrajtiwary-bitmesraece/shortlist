import os
import time
import uuid
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
WEB_ORIGIN = "https://shortlist-test.vercel.app"

# Set before shortlist_ai.app is imported (it builds the module-level app from the
# environment). Tests then build their own app from explicit settings.
os.environ["AI_JWT_SECRET"] = SECRET
os.environ["LLM_MODE"] = "fake"

from shortlist_ai.app import create_app  # noqa: E402
from shortlist_ai.settings import Settings  # noqa: E402


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, ai_jwt_secret=SECRET, web_origin=WEB_ORIGIN, llm_mode="fake")


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def make_token(secret: str = SECRET, algorithm: str = "HS256", **overrides: Any) -> str:
    """A token like the web service issues. Pass claim=None to leave a claim out."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "shortlist-web",
        "aud": "shortlist-ai",
        "sub": str(uuid.uuid4()),
        "scope": "runs",
        "iat": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, secret, algorithm=algorithm)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
