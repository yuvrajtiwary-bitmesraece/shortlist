# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Checks the tokens the web service issues (spec 3.2).

Every request needs `Authorization: Bearer <JWT>` (never a query parameter):
- user tokens (scope "runs", subject = the user's id, 10 minutes) for browser calls;
- service tokens (scope "internal", subject "service:web", 2 minutes) for server calls.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .settings import Settings, get_settings

ISSUER = "shortlist-web"
AUDIENCE = "shortlist-ai"
ALGORITHM = "HS256"
USER_SCOPE = "runs"
SERVICE_SCOPE = "internal"
SERVICE_SUBJECT = "service:web"
REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub", "scope"]
CLOCK_LEEWAY_S = 10

_bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)
QSTASH_CLOCK_TOLERANCE_S = 5


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    scope: str


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="This token can't be used here."
    )


def decode_token(token: str, settings: Settings) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.ai_jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],  # pinned: "none" and other algorithms are rejected
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": REQUIRED_CLAIMS},
            leeway=CLOCK_LEEWAY_S,
        )
    except jwt.ExpiredSignatureError as exc:
        raise _unauthorized("Token expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise _unauthorized("Invalid token.") from exc
    return Principal(subject=str(claims["sub"]), scope=str(claims["scope"]))


def _principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    if credentials is None:
        raise _unauthorized("Missing bearer token.")
    return decode_token(credentials.credentials, settings)


def require_user(principal: Annotated[Principal, Depends(_principal)]) -> Principal:
    """A signed-in user, calling from the browser."""
    if principal.scope != USER_SCOPE:
        raise _forbidden()
    try:
        uuid.UUID(principal.subject)
    except ValueError as exc:
        raise _forbidden() from exc
    return principal


def require_service(principal: Annotated[Principal, Depends(_principal)]) -> Principal:
    """The web service, calling server to server."""
    if principal.scope != SERVICE_SCOPE or principal.subject != SERVICE_SUBJECT:
        raise _forbidden()
    return principal


UserPrincipal = Annotated[Principal, Depends(require_user)]
ServicePrincipal = Annotated[Principal, Depends(require_service)]


def qstash_signed(settings: Settings, signature: str, body: bytes, path: str) -> bool:
    """True only for a request QStash signed for exactly AI_BASE_URL + `path` and this
    body (spec 3.13, 7): the `Upstash-Signature` JWT, checked by the qstash SDK against
    the current or the next signing key. No keys configured: nothing passes."""
    current = settings.qstash_current_signing_key
    upcoming = settings.qstash_next_signing_key
    if current is None or upcoming is None or not signature:
        return False
    from qstash import Receiver  # only here: it adds a fifth to the start-up time
    from qstash.errors import SignatureError

    try:
        text = body.decode("utf-8")
        Receiver(current.get_secret_value(), upcoming.get_secret_value()).verify(
            signature=signature,
            body=text,
            url=settings.ai_base_url + path,
            clock_tolerance=QSTASH_CLOCK_TOLERANCE_S,
        )
    except (SignatureError, UnicodeDecodeError):
        logger.warning("qstash signature refused path=%s", path)
        return False
    return True
