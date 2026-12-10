# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""config/settings/container.py: the Docker image's settings for docker-compose (spec 10)."""

import importlib
import sys

import pytest
from django.core.exceptions import ImproperlyConfigured

from config.settings import base


def _load() -> object:
    sys.modules.pop("config.settings.container", None)
    return importlib.import_module("config.settings.container")


def test_whitenoise_comes_right_after_security(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "SECRET_KEY", "x" * 50)
    container = _load()
    middleware: list[str] = container.MIDDLEWARE  # type: ignore[attr-defined]
    security = middleware.index("django.middleware.security.SecurityMiddleware")
    assert middleware[security + 1] == "whitenoise.middleware.WhiteNoiseMiddleware"
    assert middleware.count("whitenoise.middleware.WhiteNoiseMiddleware") == 1
    assert "whitenoise.middleware.WhiteNoiseMiddleware" not in base.MIDDLEWARE  # Vercel: no
    assert container.DEBUG is False  # type: ignore[attr-defined]


def test_needs_a_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "SECRET_KEY", "")
    with pytest.raises(ImproperlyConfigured):
        _load()
