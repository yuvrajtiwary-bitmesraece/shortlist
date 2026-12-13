# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""HMAC between EarlyBird and Shortlist (spec 3.2), both ways.

Header `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">` with
EARLYBIRD_SHARED_SECRET. A timestamp more than 300 s off is refused, and the compare is
constant-time. The test vectors in tests/fixtures/earlybird/hmac_vectors.json are the
ones EarlyBird's tests check too (Appendix A).
"""

import hashlib
import hmac

HEADER = "X-Signature"
TOLERANCE_S = 300
MAX_TIMESTAMP_DIGITS = 12


def _mac(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode("ascii") + b"." + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def sign(body: bytes, secret: str, now: int) -> str:
    """The header value for `body`, signed at `now` (unix seconds)."""
    timestamp = str(int(now))
    return f"t={timestamp},v1={_mac(secret, timestamp, body)}"


def verify(header: str, body: bytes, secret: str, now: int) -> bool:
    """True only for a signature over exactly this body, made with this secret within
    300 s of `now`. No secret configured: nothing passes."""
    if not secret or not header:
        return False
    fields: dict[str, str] = {}
    for item in header.split(","):
        key, sep, value = item.strip().partition("=")
        if sep and key not in fields:
            fields[key] = value.strip()
    timestamp, given = fields.get("t", ""), fields.get("v1", "")
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > MAX_TIMESTAMP_DIGITS:
        return False
    if not given:
        return False
    if abs(now - int(timestamp)) > TOLERANCE_S:
        return False
    return hmac.compare_digest(_mac(secret, timestamp, body), given.lower())
