# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Signing test requests the way QStash does (spec 9: QStash signature test vectors).

QStash's `Upstash-Signature` is an HS256 JWT: issuer "Upstash", subject = the URL it
calls, `body` = the body's SHA-256 (base64url), plus exp/nbf. These keys are test-only.
"""

import base64
import hashlib
import time
from typing import Any

import jwt

CURRENT_KEY = "sig_test_current_key_not_real_000000000"
NEXT_KEY = "sig_test_next_key_not_real_11111111111111"
BASE = "https://shortlist-test.vercel.app"


def body_hash(body: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")


def signature(
    url: str, body: bytes, *, key: str = CURRENT_KEY, expires_in: int = 300, **claims: Any
) -> str:
    now = int(time.time())
    payload = {
        "iss": "Upstash",
        "sub": url,
        "exp": now + expires_in,
        "nbf": now - 1,
        "iat": now,
        "jti": f"jwt_{now}",
        "body": body_hash(body),
        **claims,
    }
    return jwt.encode(payload, key, algorithm="HS256")


SETTINGS = {
    "QSTASH_CURRENT_SIGNING_KEY": CURRENT_KEY,
    "QSTASH_NEXT_SIGNING_KEY": NEXT_KEY,
    "QSTASH_TOKEN": "qstash-test-token-not-real",
    "WEB_BASE_URL": BASE,
}
