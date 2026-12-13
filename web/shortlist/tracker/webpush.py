# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Browser notifications (Web Push) without any outside account.

The browser hands Shortlist a subscription: an address at its own push service (Google's
for Chrome, Mozilla's for Firefox, Apple's for Safari, Microsoft's for Edge) and two
keys. A message is encrypted for that browser alone (RFC 8291, aes128gcm) and signed
with Shortlist's own key pair (VAPID, RFC 8292), so the push service can't read it and
knows which site sent it. No account or fee: the key pair is generated once and kept in
VAPID_PRIVATE_KEY; the public half is worked out from it.

Only push services' own hosts are ever called, so a made-up subscription can't make
Shortlist send requests anywhere else.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.conf import settings

# httpx and cryptography are imported where they're used: only reminders need them,
# so a new instance doesn't load them for every other page.
if TYPE_CHECKING:
    import httpx
    from cryptography.hazmat.primitives.asymmetric import ec

logger = logging.getLogger(__name__)

RECORD_SIZE = 4096
TTL_S = 24 * 3600  # a phone that's off for a day still gets it
TIMEOUT_S = 10
MAX_PAYLOAD = 3000  # the services take about 4 KB once encrypted

# The push services browsers use today: Chrome, Android, Opera and Samsung Internet;
# Firefox; Safari. Edge's (and some of Apple's) have many hosts, one DNS label in front of
# a fixed ending. Anything else is refused when a browser subscribes and again on sending.
PUSH_HOSTS = {
    "fcm.googleapis.com": "fcm.googleapis.com",
    "updates.push.services.mozilla.com": "updates.push.services.mozilla.com",
    "web.push.apple.com": "web.push.apple.com",
}
HOST_ENDINGS = (".push.apple.com", ".notify.windows.com")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

SENT = "sent"
GONE = "gone"  # the browser dropped the subscription: delete it
FAILED = "failed"  # try again another day


def b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def target(endpoint: str) -> "httpx.URL | None":
    """Where a subscription's messages go, rebuilt from the list above: the host is one of
    Shortlist's own strings (or one DNS label before one of its endings), and only the
    path and query come from the browser. None for any other address."""
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        return None
    pinned = PUSH_HOSTS.get(host)
    if pinned is None:
        for ending in HOST_ENDINGS:
            label = host.removesuffix(ending)
            if label != host and _LABEL.fullmatch(label):
                pinned = label + ending
                break
    if pinned is None:
        return None
    import httpx

    url = httpx.URL(scheme="https", host=pinned, path=parts.path or "/")
    return url.copy_with(query=parts.query.encode()) if parts.query else url


def allowed_endpoint(endpoint: str) -> bool:
    return target(endpoint) is not None


# --- Shortlist's key pair (VAPID) ---


def _private_key() -> "ec.EllipticCurvePrivateKey | None":
    raw = settings.VAPID_PRIVATE_KEY
    if not raw:
        return None
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        secret = b64decode(raw.strip())
        if len(secret) != 32:
            raise ValueError("a P-256 private key is 32 bytes")
        return ec.derive_private_key(int.from_bytes(secret, "big"), ec.SECP256R1())
    except ValueError:
        logger.warning("VAPID_PRIVATE_KEY isn't a valid P-256 private key")
        return None


def available() -> bool:
    return _private_key() is not None


def _raw_public(key: "ec.EllipticCurvePublicKey") -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def public_key() -> str:
    """The `applicationServerKey` browsers subscribe with (base64url, 65 bytes)."""
    key = _private_key()
    return b64encode(_raw_public(key.public_key())) if key else ""


def vapid_header(endpoint: str, now: float | None = None) -> str:
    key = _private_key()
    url = target(endpoint)
    if key is None or url is None:
        raise RuntimeError("VAPID_PRIVATE_KEY isn't set, or that isn't a push service")
    claims = {
        "aud": f"https://{url.host}",
        "exp": int((now or time.time()) + 12 * 3600),  # at most 24 h (RFC 8292)
        "sub": settings.WEB_BASE_URL,
    }
    import jwt  # here: see runs/ai_tokens.py

    token = jwt.encode(claims, key, algorithm="ES256")
    return f"vapid t={token}, k={b64encode(_raw_public(key.public_key()))}"


# --- Encryption (RFC 8291) ---


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(
    payload: bytes,
    p256dh: str,
    auth: str,
    *,
    server_key: "ec.EllipticCurvePrivateKey | None" = None,
    salt: bytes | None = None,
) -> bytes:
    """One aes128gcm record for the browser that owns `p256dh` and `auth`. `server_key`
    and `salt` are fresh each time; tests pass the RFC's to check the output."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ua_public = b64decode(p256dh)
    auth_secret = b64decode(auth)
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_public = _raw_public(server_key.public_key())
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh_secret = server_key.exchange(ec.ECDH(), peer)

    prk_key = _hmac(auth_secret, ecdh_secret)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = _hmac(prk_key, key_info + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]

    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + ciphertext


# --- Sending ---


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    url: str  # a path on this site
    tag: str = "shortlist-reminder"  # a newer one replaces the older on the device

    def payload(self) -> bytes:
        data: dict[str, Any] = {
            "title": self.title[:120],
            "body": self.body[:400],
            "url": self.url if self.url.startswith("/") else "/",
            "tag": self.tag,
        }
        return json.dumps(data, ensure_ascii=False).encode()[:MAX_PAYLOAD]


def send(client: "httpx.Client", endpoint: str, p256dh: str, auth: str, message: Message) -> str:
    import httpx

    url = target(endpoint)
    if url is None:
        return GONE
    try:
        body = encrypt(message.payload(), p256dh, auth)
    except (ValueError, TypeError):
        return GONE  # keys that don't work can't start working
    headers = {
        "Authorization": vapid_header(endpoint),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(TTL_S),
        "Urgency": "normal",
    }
    try:
        response = client.post(url, content=body, headers=headers, timeout=TIMEOUT_S)
    except httpx.HTTPError as error:
        logger.info("push failed: %s", type(error).__name__)
        return FAILED
    if response.status_code in (200, 201, 202):
        return SENT
    if response.status_code in (404, 410):
        return GONE
    logger.info("push refused with %s", response.status_code)
    return FAILED
