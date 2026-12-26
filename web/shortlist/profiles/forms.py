# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Forms for onboarding: the resume upload and the editable confirm screen (spec 1.1, 3.4).

The confirm screen is one profile form plus a formset per section (education,
experience, projects, and other sections such as open source). Each formset has one
spare blank form, so people can add an entry without JavaScript; blank forms are skipped.
"""

import re
from decimal import Decimal
from typing import Any

from django import forms
from django.core.validators import MaxValueValidator, MinValueValidator, URLValidator

from . import pdf
from .github import clean_username
from .models import LINE_MAX

INPUT = "field"  # tailwind/input.css
AREA = INPUT + " font-mono field-grow"
MAX_LINKS = 5
MAX_LINK = 500
_URL = URLValidator(schemes=["http", "https"])


# What resumes use as bullets. "o" is Word's second level, when a capital follows it.
_BULLET = re.compile(
    r"^\s*(?:[•●○◦▪▫■□‣⁃∙·➢➤►▶❖◆♦✓✔✦➔➜\ue000-\uf8ff*>–—-]+\s*|o\s+(?=[A-Z]))"  # noqa: RUF001
)


def _lines(value: str) -> list[str]:
    """One item per line; leading bullet symbols and blank lines dropped."""
    out = []
    for line in value.splitlines():
        line = _BULLET.sub("", line).strip()
        if line:
            out.append(line)
    return out


def _items(value: str) -> list[str]:
    """Comma- or newline-separated items, de-duplicated (case-insensitive), order kept.
    Commas in brackets don't separate: "AWS (EC2, S3)" is one item."""
    seen: set[str] = set()
    out = []
    for item in re.split(r"\n|,(?![^(\n]*\))", value):
        item = item.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


class _Styled(forms.Form):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            css = AREA if isinstance(field.widget, forms.Textarea) else INPUT
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", css)


class ResumeUploadForm(_Styled):
    # The input sits hidden inside the drop zone (profiles/_upload_form.html): its label
    # is the zone, so a click, a tap or Space on the focused input opens the picker.
    resume = forms.FileField(
        label="Your resume",
        widget=forms.ClearableFileInput(
            attrs={"accept": "application/pdf,.pdf", "class": "sr-only"}
        ),
    )
    github_username = forms.CharField(label="GitHub username", max_length=100, required=False)

    def clean_resume(self) -> bytes:
        upload = self.cleaned_data["resume"]
        if upload.size > pdf.MAX_BYTES:
            raise forms.ValidationError(pdf.TOO_BIG)
        data: bytes = upload.read()
        try:
            pdf.check_upload(data)
        except pdf.ResumeFileError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return data

    def clean_github_username(self) -> str:
        raw = self.cleaned_data["github_username"]
        if not raw.strip():
            return ""
        username = clean_username(raw)
        if not username:
            raise forms.ValidationError("That doesn't look like a GitHub username.")
        return username


class ProfileForm(_Styled):
    full_name = forms.CharField(max_length=200)
    contact_email = forms.EmailField(label="Email", required=False)
    phone = forms.CharField(max_length=30, required=False)
    city = forms.CharField(max_length=100, required=False)
    linkedin = forms.URLField(label="LinkedIn URL", max_length=500, required=False)
    github_username = forms.CharField(label="GitHub username", max_length=100, required=False)
    portfolio = forms.URLField(label="Portfolio URL", max_length=500, required=False)
    grad_year = forms.IntegerField(
        label="Graduation year",
        required=False,
        validators=[MinValueValidator(1950), MaxValueValidator(2100)],
    )
    years_experience = forms.DecimalField(
        label="Years of full-time work experience",
        max_digits=4,
        decimal_places=1,
        min_value=Decimal(0),
        max_value=Decimal(60),
        initial=Decimal(0),
    )
    skills = forms.CharField(
        label="Skills (comma-separated)", widget=forms.Textarea(attrs={"rows": 3}), required=False
    )
    skill_lines = forms.CharField(
        label="Skills section, one line per row",
        widget=forms.Textarea(attrs={"rows": 4}),
        required=False,
    )
    achievements = forms.CharField(
        label="Achievements, one per row", widget=forms.Textarea(attrs={"rows": 4}), required=False
    )

    def clean_github_username(self) -> str:
        raw = self.cleaned_data["github_username"]
        if not raw.strip():
            return ""
        username = clean_username(raw)
        if not username:
            raise forms.ValidationError("That doesn't look like a GitHub username.")
        return username

    def clean_skills(self) -> list[str]:
        return [s[:80] for s in _items(self.cleaned_data["skills"])][:150]

    def clean_skill_lines(self) -> list[str]:
        return _lines(self.cleaned_data["skill_lines"])[:20]

    def clean_achievements(self) -> list[str]:
        return _lines(self.cleaned_data["achievements"])[:30]


def _clean_links(value: str) -> list[str]:
    """One web address per line; https:// added when missing; duplicates dropped."""
    links: list[str] = []
    for line in _lines(value):
        url = line if re.match(r"^https?://", line, re.IGNORECASE) else "https://" + line
        try:
            _URL(url)
        except forms.ValidationError as exc:
            raise forms.ValidationError(f"{line[:60]} isn't a web address.") from exc
        if len(url) > MAX_LINK:
            raise forms.ValidationError("A link can be at most 500 characters.")
        if url not in links:
            links.append(url)
    if len(links) > MAX_LINKS:
        raise forms.ValidationError(f"Up to {MAX_LINKS} links each.")
    return links


def _links_field(help_text: str) -> forms.CharField:
    return forms.CharField(
        label="Links, one per row",
        widget=forms.Textarea(attrs={"rows": 2}),
        required=False,
        help_text=help_text,
    )


class _EntryForm(_Styled):
    """Bullets are one per line, kept word for word."""

    bullets = forms.CharField(
        label="Bullets, one per row", widget=forms.Textarea(attrs={"rows": 4}), required=False
    )
    flagged = forms.CharField(widget=forms.HiddenInput, required=False)

    def clean_bullets(self) -> list[str]:
        return _lines(self.cleaned_data["bullets"])[:30]


class EducationForm(_Styled):
    school = forms.CharField(max_length=LINE_MAX)
    degree = forms.CharField(max_length=LINE_MAX, required=False)
    field = forms.CharField(label="Field of study", max_length=LINE_MAX, required=False)
    location = forms.CharField(max_length=LINE_MAX, required=False)
    start = forms.CharField(max_length=40, required=False)
    end = forms.CharField(max_length=40, required=False)
    score = forms.CharField(label="CGPA / %", max_length=40, required=False)


class ExperienceForm(_EntryForm):
    title = forms.CharField(label="Role", max_length=LINE_MAX)
    org = forms.CharField(label="Company", max_length=LINE_MAX)
    location = forms.CharField(max_length=LINE_MAX, required=False)
    start = forms.CharField(max_length=40, required=False)
    end = forms.CharField(max_length=40, required=False)

    field_order = ["title", "org", "location", "start", "end", "bullets"]


class ProjectForm(_EntryForm):
    name = forms.CharField(max_length=LINE_MAX)
    tech = forms.CharField(label="Tech (comma-separated)", max_length=500, required=False)
    start = forms.CharField(max_length=40, required=False)
    end = forms.CharField(max_length=40, required=False)
    links = _links_field("For example the code and a live demo.")

    field_order = ["name", "tech", "start", "end", "links", "bullets"]

    def clean_tech(self) -> list[str]:
        return [t[:60] for t in _items(self.cleaned_data["tech"])][:30]

    def clean_links(self) -> list[str]:
        return _clean_links(self.cleaned_data["links"])


class OtherForm(_EntryForm):
    """Open source, publications, leadership, volunteering: anything else on the resume."""

    section = forms.CharField(
        max_length=80, help_text="As your resume names it, for example Open Source."
    )
    title = forms.CharField(
        max_length=LINE_MAX, help_text="Your role or contribution, or the paper or award."
    )
    org = forms.CharField(label="Organisation or project", max_length=LINE_MAX, required=False)
    start = forms.CharField(max_length=40, required=False)
    end = forms.CharField(max_length=40, required=False)
    links = _links_field("For example the merged pull request or the paper.")

    field_order = ["section", "title", "org", "start", "end", "links", "bullets"]

    def clean_links(self) -> list[str]:
        return _clean_links(self.cleaned_data["links"])


EducationFormSet = forms.formset_factory(EducationForm, extra=1, can_delete=True, max_num=10)
ExperienceFormSet = forms.formset_factory(ExperienceForm, extra=1, can_delete=True, max_num=20)
ProjectFormSet = forms.formset_factory(ProjectForm, extra=1, can_delete=True, max_num=20)
OtherFormSet = forms.formset_factory(OtherForm, extra=1, can_delete=True, max_num=20)


def kept(formset: forms.BaseFormSet) -> list[dict[str, Any]]:
    """Cleaned data of the forms to save. A spare form left blank has empty cleaned_data,
    and a form ticked "Remove" isn't validated at all, so both drop out here."""
    return [
        f.cleaned_data for f in formset.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")
    ]


class GitHubImportForm(_Styled):
    github_username = forms.CharField(label="GitHub username", max_length=100)

    def clean_github_username(self) -> str:
        username = clean_username(self.cleaned_data["github_username"])
        if not username:
            raise forms.ValidationError("That doesn't look like a GitHub username.")
        return username
