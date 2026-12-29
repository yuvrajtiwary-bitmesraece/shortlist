# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""PDF uploads to Supabase Storage through its S3 API (spec 3.7).

Supabase's S3 endpoint expects AWS Signature Version 4, path-style URLs
(`{endpoint}/{bucket}/{key}`), and keys that bypass row-level security (server only).
One signed PUT needs about 40 lines of standard-library code, so there's no boto3
(tens of MB in the function bundle). The signer reproduces AWS's published worked
examples byte for byte (tests/test_storage_unit.py).
"""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol
from urllib.parse import quote, urlsplit

from .settings import Settings

if TYPE_CHECKING:
    import httpx

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"
TIMEOUT_S = 20.0
NOT_CONFIGURED = "PDF storage isn't set up yet. Add the STORAGE_S3_* settings."
UPLOAD_FAILED = "We couldn't save your PDF. Please try again."


class StorageError(Exception):
    def __init__(self, message: str = UPLOAD_FAILED) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class StorageConfig:
    endpoint: str  # https://<ref>.storage.supabase.co/storage/v1/s3
    region: str
    access_key_id: str
    secret_access_key: str
    bucket: str

    @classmethod
    def from_settings(cls, settings: Settings) -> "StorageConfig | None":
        secret = settings.storage_s3_secret_access_key
        if not (
            settings.storage_s3_endpoint
            and settings.storage_s3_region
            and settings.storage_s3_access_key_id
            and secret
        ):
            return None
        return cls(
            endpoint=settings.storage_s3_endpoint.rstrip("/"),
            region=settings.storage_s3_region,
            access_key_id=settings.storage_s3_access_key_id,
            secret_access_key=secret.get_secret_value(),
            bucket=settings.storage_bucket,
        )

    def object_url(self, key: str) -> str:
        return f"{self.endpoint}/{self.bucket}/{key}"


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def signing_key(secret: str, date: str, region: str) -> bytes:
    key = _hmac(("AWS4" + secret).encode(), date)
    for part in (region, SERVICE, "aws4_request"):
        key = _hmac(key, part)
    return key


def canonical_uri(path: str) -> str:
    """Each segment percent-encoded once, slashes kept (S3 doesn't double-encode)."""
    return "/".join(quote(segment, safe="-_.~") for segment in path.split("/")) or "/"


def sign_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    payload_sha256: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    now: datetime | None = None,
) -> dict[str, str]:
    """Headers for a header-signed request: the given ones plus host, x-amz-date,
    x-amz-content-sha256 and Authorization. Every header passed in is signed."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    parts = urlsplit(url)
    signed = {k.lower(): " ".join(v.split()) for k, v in headers.items()}
    signed["host"] = parts.netloc
    signed["x-amz-date"] = stamp
    signed["x-amz-content-sha256"] = payload_sha256
    names = sorted(signed)
    canonical = "\n".join(
        [
            method,
            canonical_uri(parts.path),
            parts.query,  # callers pass none, or an already-canonical query
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            payload_sha256,
        ]
    )
    scope = f"{stamp[:8]}/{region}/{SERVICE}/aws4_request"
    to_sign = "\n".join([ALGORITHM, stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    signature = hmac.new(
        signing_key(secret_access_key, stamp[:8], region), to_sign.encode(), hashlib.sha256
    ).hexdigest()
    signed["authorization"] = (
        f"{ALGORITHM} Credential={access_key_id}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )
    return signed


class Storage(Protocol):
    async def put(self, key: str, body: bytes, content_type: str) -> None: ...


class S3Storage:
    def __init__(self, config: StorageConfig, transport: "httpx.AsyncBaseTransport | None" = None):
        self._config = config
        self._transport = transport

    async def put(self, key: str, body: bytes, content_type: str) -> None:
        import httpx  # not at start-up: only a run that makes a PDF needs it

        url = self._config.object_url(key)
        headers = sign_request(
            method="PUT",
            url=url,
            headers={"content-type": content_type},
            payload_sha256=hashlib.sha256(body).hexdigest(),
            access_key_id=self._config.access_key_id,
            secret_access_key=self._config.secret_access_key,
            region=self._config.region,
        )
        headers.pop("host")  # httpx sets it from the URL (the same value)
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=TIMEOUT_S, trust_env=False
            ) as client:
                response = await client.put(url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError() from exc
        if response.status_code >= 300:
            raise StorageError()


class MissingStorage:
    """Storage isn't configured: rendering says so instead of failing obscurely."""

    async def put(self, key: str, body: bytes, content_type: str) -> None:
        raise StorageError(NOT_CONFIGURED)


def get_storage(settings: Settings) -> Storage:
    config = StorageConfig.from_settings(settings)
    return S3Storage(config) if config else MissingStorage()
