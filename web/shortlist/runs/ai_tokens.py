# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Short-lived tokens for calling the AI service (spec 3.2).

- User tokens: the browser calls the AI service directly (run streams). 10 minutes,
  scope "runs", subject = the user's id. The browser keeps them in memory only.
- Service tokens: this server calls the AI service. 2 minutes, scope "internal".

Both are HS256 JWTs signed with AI_JWT_SECRET, which only the two services know.
The AI service checks issuer, audience, expiry and scope on every request.
"""

import uuid
from datetime import UTC, datetime, timedelta

from django.conf import settings

ISSUER = "shortlist-web"
AUDIENCE = "shortlist-ai"
ALGORITHM = "HS256"

USER_SCOPE = "runs"
USER_TOKEN_TTL = timedelta(minutes=10)

SERVICE_SCOPE = "internal"
SERVICE_SUBJECT = "service:web"
SERVICE_TOKEN_TTL = timedelta(minutes=2)


def _encode(subject: str, scope: str, ttl: timedelta, now: datetime | None) -> str:
    secret = settings.AI_JWT_SECRET
    if not secret:
        raise RuntimeError("AI_JWT_SECRET is not set.")
    issued = now or datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": subject,
        "scope": scope,
        "iat": int(issued.timestamp()),
        "exp": int((issued + ttl).timestamp()),
    }
    import jwt  # here: ~70 ms that a cold start needn't pay for pages that make no token

    return jwt.encode(claims, secret, algorithm=ALGORITHM)


def issue_user_token(user_id: uuid.UUID, now: datetime | None = None) -> str:
    return _encode(str(user_id), USER_SCOPE, USER_TOKEN_TTL, now)


def issue_service_token(now: datetime | None = None) -> str:
    return _encode(SERVICE_SUBJECT, SERVICE_SCOPE, SERVICE_TOKEN_TTL, now)
