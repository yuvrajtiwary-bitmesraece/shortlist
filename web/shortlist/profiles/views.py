# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Onboarding pages (spec 1.1, 3.4, 3.16): upload → confirm → done (evidence + GitHub)."""

from typing import cast
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import dateformat, timezone
from django.views.decorators.http import require_http_methods, require_POST
from django_htmx.http import HttpResponseClientRedirect

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.keys import own
from shortlist.runs.ai_client import AIServiceError

from . import display, forms, github, pdf, services
from .models import EvidenceItem, Profile, ResumeUpload

TOO_MANY_IMPORTS = "You've imported from GitHub 10 times today. Try again tomorrow."


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


def _go(request: HttpRequest, url: str) -> HttpResponse:
    """Redirect that also works for HTMX requests (a plain 302 would be swapped in)."""
    if getattr(request, "htmx", False):
        return HttpResponseClientRedirect(url)
    return redirect(url)


@login_required
def onboarding(request: HttpRequest) -> HttpResponse:
    """Send people to the step they're on: where sign-in lands. Once set up, that's their
    jobs; with no evidence left, the Evidence page, to add some."""
    user = _user(request)
    profile = services.get_profile(user)
    if profile.onboarding_state == Profile.Onboarding.DONE:
        if EvidenceItem.objects.filter(user=user, archived_at__isnull=True).exists():
            return redirect("jobs")
        return redirect("onboarding_done")
    upload = (
        ResumeUpload.objects.filter(user=user, extraction__isnull=False)
        .order_by("-extracted_at")
        .first()
    )
    if profile.onboarding_state == Profile.Onboarding.CONFIRM and upload is not None:
        return redirect("onboarding_confirm", upload_id=upload.id)
    return redirect("onboarding_resume")


@login_required
@require_http_methods(["GET", "POST"])
def resume(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    profile = services.get_profile(user)
    form = forms.ResumeUploadForm(
        request.POST or None,
        request.FILES or None,
        initial={"github_username": profile.github_username},
    )
    key_url = ""
    if request.method == "POST" and form.is_valid():
        try:
            result = services.process_upload(
                user, form.cleaned_data["resume"], form.cleaned_data["github_username"]
            )
        except pdf.ResumeFileError as exc:
            form.add_error("resume", str(exc))
        except services.UploadLimitReached as exc:
            form.add_error("resume", exc.message)
            key_url = own.key_url("gemini", reverse("onboarding_resume"))
        except AIServiceError as exc:
            form.add_error(None, exc.message)
        else:
            if result.reused:
                messages.warning(request, same_file_notice(result.upload))
            return _go(request, reverse("onboarding_confirm", args=[result.upload.id]))
    htmx = bool(getattr(request, "htmx", False))
    template = "profiles/_upload_form.html" if htmx else "profiles/resume.html"
    return render(request, template, {"form": form, "gemini_key_url": key_url})


def same_file_notice(upload: ResumeUpload) -> str:
    """Says plainly that the file is byte for byte one uploaded before, and when."""
    local = timezone.localtime(upload.created_at)
    seeing = "what you saved from it" if services.is_current(upload) else "that reading again"
    when = f"{dateformat.format(local, 'j M')} at {dateformat.format(local, 'g:i A')} IST"
    return (
        f"This is the same PDF you uploaded on {when}, so you're seeing {seeing}. "
        "If you changed your resume, pick the new file. On a phone, choose it from "
        "Downloads, not Recent, which can hand over an older copy with the same name."
    )


@login_required
@require_http_methods(["GET", "POST"])
def confirm(request: HttpRequest, upload_id: UUID) -> HttpResponse:
    user = _user(request)
    upload = get_object_or_404(ResumeUpload, id=upload_id, user=user)
    if not upload.extraction:
        return redirect("onboarding_resume")
    profile = services.get_profile(user)
    # What they saved from this file, or (asked for, or never saved) our reading of it.
    can_choose = services.is_current(upload)
    saved = can_choose and "original" not in request.GET
    initial = (services.saved_initial if saved else services.confirm_initial)(profile, upload)

    if request.method == "POST":
        profile_form = forms.ProfileForm(request.POST, initial=initial["profile"])
        education = forms.EducationFormSet(request.POST, prefix="edu")
        experience = forms.ExperienceFormSet(request.POST, prefix="exp")
        projects = forms.ProjectFormSet(request.POST, prefix="proj")
        other = forms.OtherFormSet(request.POST, prefix="oth")
        checks = [f.is_valid() for f in (profile_form, education, experience, projects, other)]
        if all(checks):
            services.save_confirmed(
                user,
                upload,
                profile_form.cleaned_data,
                forms.kept(education),
                forms.kept(experience),
                forms.kept(projects),
                forms.kept(other),
            )
            messages.success(request, "Profile saved. Your evidence is ready to use.")
            return redirect("onboarding_done")
    else:
        profile_form = forms.ProfileForm(initial=initial["profile"])
        education = forms.EducationFormSet(initial=initial["education"], prefix="edu")
        experience = forms.ExperienceFormSet(initial=initial["experience"], prefix="exp")
        projects = forms.ProjectFormSet(initial=initial["projects"], prefix="proj")
        other = forms.OtherFormSet(initial=initial["other"], prefix="oth")

    return render(
        request,
        "profiles/confirm.html",
        {
            "upload": upload,
            "profile_form": profile_form,
            "education": education,
            "experience": experience,
            "projects": projects,
            "other": other,
            "saved": saved,
            "can_choose": can_choose,
            "flagged_count": 0 if saved else len((upload.extraction or {}).get("not_verbatim", [])),
        },
    )


@login_required
def done(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    profile = services.get_profile(user)
    items = list(
        EvidenceItem.objects.filter(user=user, archived_at__isnull=True)
        .only("id", "source", "source_ref", "text", "url", "embedding_model")
        .order_by("source", "created_at", "id")
    )
    resume_items = [i for i in items if i.source in EvidenceItem.RESUME_SOURCES]
    return render(
        request,
        "profiles/done.html",
        {
            "profile": profile,
            "resume_items": resume_items,
            "resume_groups": display.group(resume_items),
            "contact": services.owner_contact(user),
            "upload": services.current_upload(user) if resume_items else None,
            "github_items": [i for i in items if i.source in EvidenceItem.GITHUB_SOURCES],
            "pending": services.pending_embeddings(user),
            "github_form": forms.GitHubImportForm(
                initial={"github_username": profile.github_username}
            ),
        },
    )


@login_required
@require_POST
def index_evidence(request: HttpRequest) -> HttpResponse:
    """HTMX: embed evidence that has no vector yet; returns the status line."""
    user = _user(request)
    error = ""
    try:
        embedded = services.embed_pending(user)
    except AIServiceError as exc:
        error = exc.message
    pending = services.pending_embeddings(user)
    if not error and pending and not embedded:
        error = "Indexing didn't finish."  # no progress: stop the page from retrying
    return render(request, "profiles/_index_status.html", {"pending": pending, "error": error})


@login_required
@require_POST
def github_import(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    form = forms.GitHubImportForm(request.POST)
    if not form.is_valid():
        messages.error(request, "That doesn't look like a GitHub username.")
        return redirect("onboarding_done")
    if not ratelimit.hit(user, ratelimit.GITHUB_IMPORTS):
        messages.error(request, TOO_MANY_IMPORTS)
        return redirect("onboarding_done")
    try:
        result = services.import_github(user, form.cleaned_data["github_username"])
    except github.GitHubError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            f"GitHub imported: {result.created} new, {result.kept} unchanged, "
            f"{result.archived} removed.",
        )
    return redirect("onboarding_done")
