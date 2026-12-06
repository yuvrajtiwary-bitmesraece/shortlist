"""Presigned PDF links (SigV4 query signing, by hand).

The first test is AWS's published presigned-URL example ("Authenticating Requests:
Using Query Parameters", Amazon S3 API reference), with AWS's documentation-only
example credentials. Matching its signature byte for byte is the check that the
canonical request, string to sign and signing key are right."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from shortlist.resumes.storage import (
    LINK_SECONDS,
    StorageNotConfigured,
    download_url,
    presign_get,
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
