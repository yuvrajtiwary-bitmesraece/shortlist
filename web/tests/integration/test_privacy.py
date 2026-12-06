"""Privacy (spec 7): the public privacy page, export my data, and delete everything
(rows, Storage objects, LangGraph checkpoints, usage counts, then sign-out). Storage
is mocked with respx. Needs Postgres (CI)."""

import json
import secrets
from typing import Any

import httpx
import pytest
import respx
from django.db import connection
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.jobs.models import Job, UserJob
from shortlist.keys import services as keys
from shortlist.keys.models import ApiCredential, SecurityEvent
from shortlist.profiles.models import EvidenceItem, Profile
from shortlist.profiles.services import get_profile
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import LlmUsageDaily, Run

from .test_resumes import _resume

pytestmark = pytest.mark.django_db

BUCKET = "https://projectref.storage.supabase.co/storage/v1/s3/pdfs"
PDL_KEY = "pdl-test-key-not-real-1234abcd"


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.privacy@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.privacy@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


@pytest.fixture
def storage(settings: Any) -> Any:
    settings.STORAGE_S3_ENDPOINT = "https://projectref.storage.supabase.co/storage/v1/s3"
    settings.STORAGE_S3_REGION = "ap-south-1"
    settings.STORAGE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.STORAGE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_BUCKET = "pdfs"
    return settings


def everything(user: User) -> ResumeVersion:
    """A user with a profile, a phone, a key, an approved resume with a PDF and a share
    link, and some AI usage under their own key."""
    profile = get_profile(user)
    profile.full_name = "Asha Verma"
    profile.phone = "+91 98765 43210"
    profile.save()
    keys.save(user, "pdl", PDL_KEY, credits_left=None, now=timezone.now())
    _, _, version = _resume(user, run_status=Run.Status.COMPLETED, status="approved")
    version.share_token = secrets.token_urlsafe(16)  # 22 characters, unique per user
    version.save(update_fields=["share_token"])
    LlmUsageDaily.objects.create(
        pacific_date=timezone.now().date(), key_owner=str(user.pk), model="m", requests=3
    )
    return version


def test_the_privacy_page_is_public(client: Client) -> None:
    page = client.get("/privacy").content.decode()
    for text in (
        "What Shortlist keeps, and why",
        "The data map",
        "Your resume PDF",
        "Nobody: the file is never stored",
        "Google says the content sent may be used to improve its products",
        "Sign in to download your data or delete everything.",
    ):
        assert text in page, text
    assert 'action="/privacy/export"' not in page


def test_signed_in_the_page_has_the_controls(signed_in: Client) -> None:
    page = signed_in.get("/privacy").content.decode()
    assert 'action="/privacy/export"' in page and 'href="/privacy/delete"' in page
    assert 'href="/privacy"' in signed_in.get("/settings").content.decode()


def test_export_and_delete_need_sign_in(client: Client) -> None:
    for path in ("/privacy/export", "/privacy/delete"):
        response = client.post(path)
        assert response.status_code == 302 and "/accounts/login" in response["Location"]


def test_export_is_a_post(signed_in: Client) -> None:
    assert signed_in.get("/privacy/export").status_code == 405


def test_the_export_has_everything_and_no_secrets(
    signed_in: Client, user: User, other: User
) -> None:
    version = everything(user)
    everything(other)
    response = signed_in.post("/privacy/export")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Content-Disposition"].startswith('attachment; filename="shortlist-export-')
    assert response["Cache-Control"] == "no-store"
    body = response.content.decode()
    data = json.loads(body)
    assert data["format"] == 1 and data["account"]["email"] == user.email
    assert data["profile"]["full_name"] == "Asha Verma"
    assert data["profile"]["phone"] == "+91 98765 43210"  # theirs, readable
    assert "phone_enc" not in data["profile"]
    assert data["evidence"] and all("embedding" not in e for e in data["evidence"])
    assert len(data["jobs"]) == 1 and data["jobs"][0]["job"]["description"]
    assert len(data["runs"]) == 1 and len(data["resumes"]) == 1
    assert "share_token" not in data["resumes"][0]
    assert version.share_token and version.share_token not in body
    assert data["keys"] == [
        {
            "provider": "pdl",
            "last4": "abcd",
            "status": "ok",
            "created_at": data["keys"][0]["created_at"],
        }
    ]
    credential = ApiCredential.objects.get(user=user)
    assert credential.ciphertext not in body and PDL_KEY not in body
    # Only this user's rows.
    assert str(other.pk) not in body and other.email not in body
    assert SecurityEvent.objects.filter(user=user, type="export").count() == 1


def test_delete_asks_for_the_word(signed_in: Client, user: User) -> None:
    page = signed_in.get("/privacy/delete").content.decode()
    assert "Delete everything" in page and "It can&#x27;t be undone." in page
    response = signed_in.post("/privacy/delete", {"confirm": "yes"})
    assert "Type &quot;delete&quot; to confirm." in response.content.decode()
    assert User.objects.filter(pk=user.pk).exists()


def _checkpoint_table() -> None:
    """A stand-in for the AI service's LangGraph table (it isn't in web's test DB)."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE IF NOT EXISTS checkpoints (thread_id text NOT NULL)")


def _checkpoints() -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT thread_id FROM checkpoints ORDER BY thread_id")
        return [row[0] for row in cursor.fetchall()]


@respx.mock
def test_delete_everything_removes_it_all_and_signs_out(
    signed_in: Client, user: User, other: User, storage: Any
) -> None:
    version = everything(user)
    others = everything(other)
    _checkpoint_table()
    mine, theirs = str(version.run_id), str(others.run_id)
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO checkpoints VALUES (%s), (%s)", [mine, theirs])
    pdf = respx.delete(f"{BUCKET}/{version.pdf_path}").respond(204)
    user_id = user.pk

    response = signed_in.post("/privacy/delete", {"confirm": " Delete "})

    assert response.status_code == 302 and response["Location"] == "/"
    assert pdf.called and len(respx.calls) == 1  # only their own PDF
    assert not User.objects.filter(pk=user_id).exists()
    for model in (Profile, UserJob, Run, ResumeVersion, EvidenceItem, ApiCredential):
        assert not model.objects.filter(user_id=user_id).exists(), model.__name__
    assert not Job.objects.filter(owner_id=user_id).exists()  # the jobs they pasted
    assert not SecurityEvent.objects.filter(user_id=user_id).exists()
    assert not LlmUsageDaily.objects.filter(key_owner=str(user_id)).exists()
    assert _checkpoints() == [theirs]
    # The other user is untouched.
    assert Run.objects.filter(user=other).count() == 1
    assert LlmUsageDaily.objects.filter(key_owner=str(other.pk)).exists()
    # Signed out: the app sends them to sign in.
    assert "/accounts/login" in signed_in.get("/jobs/")["Location"]


@respx.mock
@pytest.mark.parametrize("reply", [httpx.Response(403), httpx.ConnectTimeout("slow")])
def test_if_storage_refuses_nothing_is_deleted(
    signed_in: Client, user: User, storage: Any, reply: Any
) -> None:
    version = everything(user)
    route = respx.delete(f"{BUCKET}/{version.pdf_path}")
    if isinstance(reply, Exception):
        route.mock(side_effect=reply)
    else:
        route.mock(return_value=reply)
    response = signed_in.post("/privacy/delete", {"confirm": "delete"})
    assert "so nothing was deleted" in response.content.decode()
    assert User.objects.filter(pk=user.pk).exists()
    assert ResumeVersion.objects.filter(pk=version.pk).exists()
    assert signed_in.get("/jobs/").status_code == 200  # still signed in


def test_without_files_storage_isnt_needed(signed_in: Client, user: User) -> None:
    get_profile(user)
    response = signed_in.post("/privacy/delete", {"confirm": "delete"})
    assert response.status_code == 302
    assert not User.objects.filter(pk=user.pk).exists()
