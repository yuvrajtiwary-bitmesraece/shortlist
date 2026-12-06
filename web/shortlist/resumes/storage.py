"""Short-lived download links for PDFs in the private bucket (spec 3.7, 7).

Supabase Storage speaks the S3 protocol, so a link is a SigV4 query-signed GET that
works for 60 seconds. It is signed by hand (no boto3, which would add ~80 MB to the
function): the signer reproduces AWS's published presigned-URL example, checked in
tests/unit/test_resume_storage.py. The secret key stays on the server; the browser
only ever gets the finished link, and only after a redirect from an endpoint that
checked who is asking.
"""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from django.conf import settings

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"
LINK_SECONDS = 60
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


class StorageNotConfigured(Exception):
    """The STORAGE_S3_* settings are missing."""


@dataclass(frozen=True)
class StorageConfig:
    endpoint: str  # https://<ref>.storage.supabase.co/storage/v1/s3
    region: str
    access_key_id: str
    secret_access_key: str
    bucket: str

    @classmethod
    def from_settings(cls) -> "StorageConfig | None":
        values = (
            settings.STORAGE_S3_ENDPOINT,
            settings.STORAGE_S3_REGION,
            settings.STORAGE_S3_ACCESS_KEY_ID,
            settings.STORAGE_S3_SECRET_ACCESS_KEY,
        )
        if not all(values):
            return None
        return cls(
            endpoint=settings.STORAGE_S3_ENDPOINT.rstrip("/"),
            region=settings.STORAGE_S3_REGION,
            access_key_id=settings.STORAGE_S3_ACCESS_KEY_ID,
            secret_access_key=settings.STORAGE_S3_SECRET_ACCESS_KEY,
            bucket=settings.STORAGE_BUCKET,
        )


def _encode(value: str) -> str:
    """S3's URI encoding: everything but unreserved characters, once."""
    return quote(value, safe="-_.~")


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def signing_key(secret: str, date: str, region: str) -> bytes:
    key = _hmac(("AWS4" + secret).encode(), date)
    for part in (region, SERVICE, "aws4_request"):
        key = _hmac(key, part)
    return key


def presign_get(
    *,
    url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    expires: int,
    now: datetime | None = None,
) -> str:
    """A GET link for `url` that works for `expires` seconds from `now`."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    parts = urlsplit(url)
    scope = f"{stamp[:8]}/{region}/{SERVICE}/aws4_request"
    query = {
        "X-Amz-Algorithm": ALGORITHM,
        "X-Amz-Credential": f"{access_key_id}/{scope}",
        "X-Amz-Date": stamp,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
    }
    canonical_query = "&".join(f"{_encode(k)}={_encode(v)}" for k, v in sorted(query.items()))
    path = "/".join(_encode(segment) for segment in parts.path.split("/")) or "/"
    canonical = "\n".join(
        ["GET", path, canonical_query, f"host:{parts.netloc}\n", "host", UNSIGNED_PAYLOAD]
    )
    to_sign = "\n".join([ALGORITHM, stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    signature = hmac.new(
        signing_key(secret_access_key, stamp[:8], region), to_sign.encode(), hashlib.sha256
    ).hexdigest()
    return f"{parts.scheme}://{parts.netloc}{path}?{canonical_query}&X-Amz-Signature={signature}"


def download_url(key: str, now: datetime | None = None) -> str:
    """A 60-second link to the object `key` in the PDF bucket."""
    config = StorageConfig.from_settings()
    if config is None:
        raise StorageNotConfigured
    return presign_get(
        url=f"{config.endpoint}/{config.bucket}/{key}",
        access_key_id=config.access_key_id,
        secret_access_key=config.secret_access_key,
        region=config.region,
        expires=LINK_SECONDS,
        now=now,
    )
