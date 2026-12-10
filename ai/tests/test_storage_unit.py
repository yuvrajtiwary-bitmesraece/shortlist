# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""PDF storage over the S3 protocol, signed by hand (SigV4, no boto3).

The signatures below are AWS's published examples for header-signed requests ("Signature
Calculations for the Authorization Header", Amazon S3 API reference), with AWS's
documentation-only example credentials. Matching them byte for byte is the check that
the canonical request, string to sign and signing key are built correctly."""

import hashlib
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from shortlist_ai import crypto
from shortlist_ai.settings import Settings
from shortlist_ai.storage import (
    NOT_CONFIGURED,
    UPLOAD_FAILED,
    MissingStorage,
    S3Storage,
    StorageConfig,
    StorageError,
    canonical_uri,
    get_storage,
    sign_request,
)

AWS_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
AWS_TIME = datetime(2013, 5, 24, tzinfo=UTC)
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def _signature(headers: dict[str, str]) -> str:
    return headers["authorization"].rsplit("Signature=", 1)[1]


def test_aws_example_get_object_with_a_range() -> None:
    headers = sign_request(
        method="GET",
        url="https://examplebucket.s3.amazonaws.com/test.txt",
        headers={"Range": "bytes=0-9"},
        payload_sha256=EMPTY_SHA,
        access_key_id=AWS_KEY_ID,
        secret_access_key=AWS_SECRET,
        region="us-east-1",
        now=AWS_TIME,
    )
    assert headers["authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )
    assert headers["x-amz-date"] == "20130524T000000Z"
    assert headers["host"] == "examplebucket.s3.amazonaws.com"


def test_aws_example_put_object_with_an_encoded_key() -> None:
    body = b"Welcome to Amazon S3."
    headers = sign_request(
        method="PUT",
        url="https://examplebucket.s3.amazonaws.com/test$file.text",
        headers={
            "Date": "Fri, 24 May 2013 00:00:00 GMT",
            "x-amz-storage-class": "REDUCED_REDUNDANCY",
        },
        payload_sha256=hashlib.sha256(body).hexdigest(),
        access_key_id=AWS_KEY_ID,
        secret_access_key=AWS_SECRET,
        region="us-east-1",
        now=AWS_TIME,
    )
    assert _signature(headers) == (
        "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"
    )
    assert (
        "SignedHeaders=date;host;x-amz-content-sha256;x-amz-date;x-amz-storage-class"
        in (headers["authorization"])
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/test$file.text", "/test%24file.text"),
        ("/pdfs/u/v/Asha_Verma_Acme.pdf", "/pdfs/u/v/Asha_Verma_Acme.pdf"),
        ("/a b/c~d", "/a%20b/c~d"),
        ("", "/"),
    ],
)
def test_canonical_uri_encodes_each_segment_once(path: str, expected: str) -> None:
    assert canonical_uri(path) == expected


CONFIG = StorageConfig(
    endpoint="https://projectref.storage.supabase.co/storage/v1/s3",
    region="ap-south-1",
    access_key_id="test-access-key",
    secret_access_key="test-secret-key",
    bucket="pdfs",
)


async def test_put_sends_a_signed_request_the_server_can_check() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    body = b"%PDF-1.7 test"
    await S3Storage(CONFIG, httpx.MockTransport(handler)).put(
        "user/version/Asha_Verma_Acme.pdf", body, "application/pdf"
    )
    (request,) = seen
    assert request.method == "PUT"
    assert str(request.url) == (
        "https://projectref.storage.supabase.co/storage/v1/s3/pdfs/user/version/Asha_Verma_Acme.pdf"
    )
    assert request.content == body
    assert request.headers["content-type"] == "application/pdf"
    assert request.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
    # Recompute the signature the way the server would, from what was sent.
    stamp = request.headers["x-amz-date"]
    expected = sign_request(
        method="PUT",
        url=str(request.url),
        headers={"content-type": "application/pdf"},
        payload_sha256=hashlib.sha256(body).hexdigest(),
        access_key_id="test-access-key",
        secret_access_key="test-secret-key",
        region="ap-south-1",
        now=datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC),
    )
    assert request.headers["authorization"] == expected["authorization"]
    assert "Credential=test-access-key/" in expected["authorization"]
    assert "/ap-south-1/s3/aws4_request" in expected["authorization"]
    assert "test-secret-key" not in str(request.headers)


@pytest.mark.parametrize("status", [400, 403, 500])
async def test_a_refused_upload_is_a_plain_error(status: int) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text="<Error/>"))
    with pytest.raises(StorageError) as caught:
        await S3Storage(CONFIG, transport).put("k.pdf", b"x", "application/pdf")
    assert caught.value.message == UPLOAD_FAILED


async def test_a_network_error_is_a_plain_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(StorageError) as caught:
        await S3Storage(CONFIG, httpx.MockTransport(handler)).put("k.pdf", b"x", "x")
    assert caught.value.message == UPLOAD_FAILED


async def test_storage_without_settings_says_what_to_set() -> None:
    settings = Settings(_env_file=None, ai_jwt_secret="x" * 32)
    storage = get_storage(settings)
    assert isinstance(storage, MissingStorage)
    with pytest.raises(StorageError) as caught:
        await storage.put("k.pdf", b"x", "application/pdf")
    assert caught.value.message == NOT_CONFIGURED


def test_storage_with_settings_uses_s3() -> None:
    settings = Settings(
        _env_file=None,
        ai_jwt_secret="x" * 32,
        storage_s3_endpoint="https://projectref.storage.supabase.co/storage/v1/s3/",
        storage_s3_region="ap-south-1",
        storage_s3_access_key_id="id",
        storage_s3_secret_access_key=SecretStr("secret"),
    )
    assert isinstance(get_storage(settings), S3Storage)
    config = StorageConfig.from_settings(settings)
    assert config is not None
    assert config.object_url("a/b.pdf") == (
        "https://projectref.storage.supabase.co/storage/v1/s3/pdfs/a/b.pdf"
    )


def test_decrypt_reads_fields_encrypted_by_any_listed_key() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = Fernet(old.encode()).encrypt(b"+91 90000 00000").decode()
    settings = Settings(
        _env_file=None, ai_jwt_secret="x" * 32, field_encryption_keys=SecretStr(f"{new}, {old}")
    )
    assert crypto.decrypt(settings, token) == "+91 90000 00000"
    assert crypto.decrypt(settings, "not-a-token") == ""
    assert crypto.decrypt(settings, "") == ""
    no_keys = Settings(_env_file=None, ai_jwt_secret="x" * 32)
    assert crypto.decrypt(no_keys, token) == ""
