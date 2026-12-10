# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Signing test requests the way QStash does: an HS256 JWT with issuer "Upstash",
subject = the URL it calls, `body` = the body's SHA-256 (base64url), exp and nbf. The
same shape as web's tests/qstash_sign.py. These keys are test-only."""

import base64
import hashlib
import time
from typing import Any

import jwt

CURRENT_KEY = "sig_test_current_key_not_real_000000000"
NEXT_KEY = "sig_test_next_key_not_real_11111111111111"
AI_BASE = "https://shortlist-ai-test.vercel.app"
SETTINGS: dict[str, Any] = {
    "ai_base_url": AI_BASE,
    "qstash_current_signing_key": CURRENT_KEY,
    "qstash_next_signing_key": NEXT_KEY,
}


def signature(url: str, body: bytes, *, key: str = CURRENT_KEY, expires_in: int = 300) -> str:
    now = int(time.time())
    digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
    payload = {
        "iss": "Upstash",
        "sub": url,
        "exp": now + expires_in,
        "nbf": now - 1,
        "iat": now,
        "jti": f"jwt_{now}",
        "body": digest,
    }
    return jwt.encode(payload, key, algorithm="HS256")
