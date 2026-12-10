# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from shortlist_ai.app import create_app
from shortlist_ai.settings import Settings

from .conftest import SECRET, WEB_ORIGIN


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "llm_mode": "fake", "version": "local"}


def test_health_can_load_what_a_run_needs(client: TestClient) -> None:
    import sys

    from shortlist_ai.api.system import WARM_MODULES

    response = client.get("/health?warm=1")
    assert response.status_code == 200 and response.json()["status"] == "ok"
    assert all(name in sys.modules for name in WARM_MODULES)


def test_cors_allows_the_web_origin(client: TestClient) -> None:
    response = client.options(
        "/v1/me",
        headers={
            "Origin": WEB_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == WEB_ORIGIN
    assert "access-control-allow-credentials" not in response.headers


def test_cors_refuses_other_origins(client: TestClient) -> None:
    response = client.options(
        "/v1/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in response.headers


def test_no_api_docs_on_deployed_services(client: TestClient) -> None:
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_api_docs_locally() -> None:
    local = Settings(_env_file=None, ai_jwt_secret=SECRET, web_origin="http://localhost:8000")
    assert TestClient(create_app(local)).get("/docs").status_code == 200


def test_short_jwt_secret_is_refused() -> None:
    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings(_env_file=None, ai_jwt_secret="too-short")


def test_blank_env_values_fall_back_to_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL_JUDGE", "")
    monkeypatch.setenv("WEB_ORIGIN", "https://shortlist-x.vercel.app/")
    settings = Settings(_env_file=None)
    assert settings.gemini_model_judge == "gemma-4-31b-it"
    assert settings.web_origin == "https://shortlist-x.vercel.app"


def test_git_sha_comes_from_vercel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERCEL_GIT_COMMIT_SHA", "0123456789abcdef0123")
    assert Settings(_env_file=None).git_sha == "0123456789ab"
