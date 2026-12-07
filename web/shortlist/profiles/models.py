"""Profiles and evidence (spec 3.3, 3.4).

Evidence items are the atoms every generated claim must trace back to: one per
resume bullet, skills line, achievement, education entry, merged PR or repo.
"""

from typing import Any

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector, SearchVectorField
from django.db import models
from pgvector.django import HnswIndex, VectorField

from shortlist.common import crypto
from shortlist.common.ids import uuid7

EMBED_DIM = 768
EVIDENCE_TEXT_MAX = 1000
# A name, title or school as the resume writes it. Generous, so a long paper title or
# contribution line is kept whole: shortening it would put words in the user's mouth.
LINE_MAX = 1000


def default_followup_days() -> dict[str, int]:
    return {"check": 5, "followup1": 7, "followup2": 14, "close": 21}


def default_trial_runs() -> int:
    return int(settings.TRIAL_RUNS_PER_USER)


class Profile(models.Model):
    class Onboarding(models.TextChoices):
        RESUME = "resume", "Upload resume"
        CONFIRM = "confirm", "Confirm profile"
        DONE = "done", "Done"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE, related_name="profile"
    )
    full_name = models.CharField(max_length=200, blank=True)
    contact_email = models.EmailField(blank=True)
    phone_enc = models.TextField(blank=True)  # Fernet token, never plaintext
    city = models.CharField(max_length=100, blank=True)
    links = models.JSONField(default=dict, blank=True)  # {"linkedin", "github", "portfolio"}
    college_name = models.CharField(max_length=LINE_MAX, blank=True)
    college_canonical = models.CharField(max_length=200, blank=True)
    college_linkedin_url = models.URLField(max_length=500, blank=True)
    degree = models.CharField(max_length=LINE_MAX, blank=True)
    field = models.CharField(max_length=LINE_MAX, blank=True)
    grad_year = models.PositiveSmallIntegerField(null=True, blank=True)
    years_experience = models.DecimalField(max_digits=4, decimal_places=1, default=0)
    skills = ArrayField(models.CharField(max_length=80), default=list, blank=True)
    github_username = models.CharField(max_length=39, blank=True)
    brief_line = models.CharField(max_length=200, blank=True)
    linkedin_premium = models.BooleanField(default=False)
    templates = models.JSONField(default=dict, blank=True)
    followup_days = models.JSONField(default=default_followup_days)
    auto_prepare = models.BooleanField(default=False)
    auto_prepare_min_score = models.PositiveSmallIntegerField(default=70)
    trial_runs_left = models.SmallIntegerField(default=default_trial_runs)
    onboarding_state = models.CharField(
        max_length=20, choices=Onboarding.choices, default=Onboarding.RESUME
    )
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "profiles"

    def __str__(self) -> str:
        return self.full_name or str(self.user_id)

    @property
    def phone(self) -> str:
        return crypto.decrypt(self.phone_enc) if self.phone_enc else ""

    @phone.setter
    def phone(self, value: str) -> None:
        self.phone_enc = crypto.encrypt(value) if value else ""


class ProfileEntry(models.Model):
    """One experience, project, education or other line. Org names, titles and dates in
    the PDF come from here, never from the model. Dates are kept exactly as written.
    `other` is anything else a resume lists (open source, publications, leadership, …),
    under the resume's own heading in `section`."""

    class Kind(models.TextChoices):
        EXPERIENCE = "experience"
        PROJECT = "project"
        EDUCATION = "education"
        OTHER = "other"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile_entries"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    section = models.CharField(max_length=80, blank=True)  # other: e.g. "Open Source"
    org = models.CharField(max_length=LINE_MAX, blank=True)  # company or school
    title = models.CharField(max_length=LINE_MAX, blank=True)  # role, project name, degree
    field = models.CharField(max_length=LINE_MAX, blank=True)  # education: field of study
    location = models.CharField(max_length=LINE_MAX, blank=True)
    start_date = models.CharField(max_length=40, blank=True)
    end_date = models.CharField(max_length=40, blank=True)
    score = models.CharField(max_length=40, blank=True)  # education: CGPA / percentage
    tech = ArrayField(models.CharField(max_length=60), default=list, blank=True)  # projects
    url = models.URLField(max_length=500, blank=True)  # the first of `links`
    links = ArrayField(models.URLField(max_length=500), default=list, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "profile_entries"
        indexes = [
            models.Index(fields=["user", "kind", "sort_order"], name="entries_user_kind_order")
        ]

    def __str__(self) -> str:
        return f"{self.kind}: {self.title or self.org}"


class EvidenceItem(models.Model):
    class Source(models.TextChoices):
        RESUME_BULLET = "resume_bullet"
        RESUME_SKILLS = "resume_skills"
        GITHUB_PR = "github_pr"
        GITHUB_REPO = "github_repo"
        NOTE = "note"

    RESUME_SOURCES = (Source.RESUME_BULLET, Source.RESUME_SKILLS)
    GITHUB_SOURCES = (Source.GITHUB_PR, Source.GITHUB_REPO)

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="evidence_items"
    )
    entry = models.ForeignKey(
        ProfileEntry, null=True, blank=True, on_delete=models.SET_NULL, related_name="evidence"
    )
    source = models.CharField(max_length=20, choices=Source.choices)
    source_ref = models.CharField(max_length=300)  # "Experience › UKG › bullet 3" or a PR URL
    text = models.CharField(max_length=EVIDENCE_TEXT_MAX)
    url = models.URLField(max_length=500, blank=True)
    # Full-text search vector, computed by Postgres on every write.
    tsv = models.GeneratedField(
        expression=SearchVector("text", config="english"),
        output_field=SearchVectorField(),
        db_persist=True,
    )
    embedding = VectorField(dimensions=EMBED_DIM, null=True, blank=True)
    embedding_model = models.CharField(max_length=80, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "evidence_items"
        indexes = [
            HnswIndex(
                name="evidence_embedding_hnsw",
                fields=["embedding"],
                opclasses=["vector_cosine_ops"],
            ),
            GinIndex(fields=["tsv"], name="evidence_tsv_gin"),
            models.Index(fields=["user", "archived_at"], name="evidence_user_active"),
        ]

    def __str__(self) -> str:
        return self.source_ref


class ResumeUpload(models.Model):
    """One uploaded resume. The PDF and its raw text are never stored: only a hash, the
    page count, and the structured extraction of the *masked* text until it's confirmed."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="resume_uploads"
    )
    sha256 = models.CharField(max_length=64)
    page_count = models.PositiveSmallIntegerField()
    extraction: Any = models.JSONField(null=True, blank=True)
    url_map = models.JSONField(default=dict, blank=True)  # "[URL_1]" -> "https://…"
    extracted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "resume_uploads"
        constraints = [
            models.UniqueConstraint(fields=["user", "sha256"], name="resume_uploads_user_sha256")
        ]
        indexes = [models.Index(fields=["user", "created_at"], name="resume_uploads_user_created")]

    def __str__(self) -> str:
        return f"{self.user_id} {self.sha256[:12]}"
