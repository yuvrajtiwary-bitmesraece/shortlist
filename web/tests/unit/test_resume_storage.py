# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""PDF storage: presigned links (SigV4 query signing) and deletes (SigV4 header
signing), both by hand.

The two AWS tests are AWS's published examples ("Authenticating Requests: Using Query
Parameters" and "Authenticating Requests: Using the Authorization Header", the GET
Object example, Amazon S3 API reference), with AWS's documentation-only example
credentials. Matching their signatures byte for byte is the check that the canonical
request, string to sign and signing key are right."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.resumes.storage import (
    EMPTY_SHA256,
    LINK_SECONDS,
    StorageError,
    StorageNotConfigured,
    delete_objects,
    download_url,
    presign_get,
    sign_headers,
)

AWS_TIME = datetime(2013, 5, 24, tzinfo=UTC)


def test_aws_example_presigned_get() -> None:
    url = presign_get(
        url="https://examplebucket.s3.amazonaws.com/test.txt",
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        expires=86400,
        now=AWS_TIME,
    )
    assert url == (
        "https://examplebucket.s3.amazonaws.com/test.txt"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    )


@pytest.fixture
def storage(settings: Any) -> Any:
    settings.STORAGE_S3_ENDPOINT = "https://projectref.storage.supabase.co/storage/v1/s3/"
    settings.STORAGE_S3_REGION = "ap-south-1"
    settings.STORAGE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.STORAGE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_BUCKET = "pdfs"
    return settings


def test_download_links_last_sixty_seconds(storage: Any) -> None:
    key = "0193a0b4-7a51-7cc0-8000-000000000001/v1/Asha_Verma_Zeta_Backend.pdf"
    url = download_url(key, now=AWS_TIME)
    parts = urlsplit(url)
    assert parts.netloc == "projectref.storage.supabase.co"
    assert parts.path == f"/storage/v1/s3/pdfs/{key}"
    query = parse_qs(parts.query)
    assert query["X-Amz-Expires"] == [str(LINK_SECONDS)] and LINK_SECONDS == 60
    assert query["X-Amz-Credential"] == ["test-access-key/20130524/ap-south-1/s3/aws4_request"]
    assert len(query["X-Amz-Signature"][0]) == 64
    assert "test-secret-key" not in url


def test_keys_are_encoded_once(storage: Any) -> None:
    url = download_url("user/v1/Résumé file.pdf", now=AWS_TIME)
    assert "/pdfs/user/v1/R%C3%A9sum%C3%A9%20file.pdf?" in url


def test_no_settings_no_links(settings: Any) -> None:
    settings.STORAGE_S3_ENDPOINT = ""
    with pytest.raises(StorageNotConfigured):
        download_url("k.pdf")


def test_aws_example_header_signed_get() -> None:
    headers = sign_headers(
        method="GET",
        url="https://examplebucket.s3.amazonaws.com/test.txt",
        headers={"Range": "bytes=0-9"},
        payload_hash=EMPTY_SHA256,
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        now=AWS_TIME,
    )
    assert headers["x-amz-date"] == "20130524T000000Z"
    assert headers["x-amz-content-sha256"] == EMPTY_SHA256
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request,"
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date,"
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


BUCKET_URL = "https://projectref.storage.supabase.co/storage/v1/s3/pdfs"


@respx.mock
def test_deletes_are_signed_and_a_missing_file_is_fine(storage: Any) -> None:
    gone = respx.delete(f"{BUCKET_URL}/u/v1/a.pdf").respond(204)
    missing = respx.delete(f"{BUCKET_URL}/u/v2/b.pdf").respond(404)
    delete_objects(["u/v1/a.pdf", "u/v2/b.pdf"], now=AWS_TIME)
    assert gone.called and missing.called
    sent = gone.calls.last.request.headers
    assert sent["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=test-access-key/20130524/ap-south-1/s3/aws4_request,"
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date,Signature="
    )
    assert "test-secret-key" not in str(sent)


@respx.mock
@pytest.mark.parametrize(
    "reply", [httpx.Response(403), httpx.Response(500), httpx.ConnectTimeout("slow")]
)
def test_a_refused_delete_stops_at_once(storage: Any, reply: Any) -> None:
    first = respx.delete(f"{BUCKET_URL}/u/a.pdf")
    if isinstance(reply, Exception):
        first.mock(side_effect=reply)
    else:
        first.mock(return_value=reply)
    second = respx.delete(f"{BUCKET_URL}/u/b.pdf").respond(204)
    with pytest.raises(StorageError):
        delete_objects(["u/a.pdf", "u/b.pdf"])
    assert not second.called


def test_nothing_to_delete_needs_no_storage(settings: Any) -> None:
    settings.STORAGE_S3_ENDPOINT = ""
    delete_objects([])  # no PDFs: fine without Storage settings
    with pytest.raises(StorageNotConfigured):
        delete_objects(["u/a.pdf"])
