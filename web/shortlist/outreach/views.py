# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Message settings, the job page's Messages card and application answers (spec 3.8).

Drafts are only ever shown: the user edits them on the page, copies them or opens the
email in Gmail, and sends them themselves. Edits on the page aren't saved (a new run
writes new drafts); the templates on the Settings page are what persists.
"""

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from shortlist.accounts.models import User
from shortlist.common import locks, ratelimit
from shortlist.integrations.earlybird.views import card_context as earlybird_card_context
from shortlist.jobs.mine import lock_or_404, still_has
from shortlist.jobs.models import UserJob
from shortlist.keys import own
from shortlist.keys import services as key_services
from shortlist.keys.guides import GUIDES
from shortlist.keys.models import ApiCredential
from shortlist.profiles.models import Profile
from shortlist.profiles.services import get_profile
from shortlist.resumes.views import latest_approved
from shortlist.runs import ai_client
from shortlist.tracker import services as tracker
from shortlist.tracker.models import Application, ApplicationEvent
from shortlist.tracker.reminder_views import card_context as reminders_card_context
from shortlist.tracker.views import with_card

from . import brief, gmail, revoked, templates
from .forms import AnswersForm, MessageSettingsForm
from .models import OutreachDraft

ALREADY_ANSWERING = "Already writing answers for this job. Give it a few seconds."
TOO_MANY_ANSWERS = (
    "You've drafted answers 10 times today for free. Add your free Gemini key to keep "
    "going, or try again tomorrow."
)
LINKEDIN_NOTE_LIMIT = (
    "Free LinkedIn allows only 5 notes a month. Use them for your top picks; for others, "
    "send the request without a note and message after they accept."
)
MESSAGE_KINDS = (
    OutreachDraft.Kind.CONNECTION_NOTE,
    OutreachDraft.Kind.REFERRAL_REQUEST,
    OutreachDraft.Kind.COLD_EMAIL,
)
ANSWERS_SHOWN = 10


def in_words(steps: list[str]) -> str:
    """["left out the location", "shortened your brief"] → "left out the location and
    shortened your brief"."""
    if len(steps) <= 1:
        return "".join(steps)
    return ", ".join(steps[:-1]) + " and " + steps[-1]


def _user(request: HttpRequest) -> User:
    return cast("User", request.user)


# --- Settings ---


def _initial(profile: Profile) -> dict[str, Any]:
    return {
        "brief_line": profile.brief_line,
        "linkedin_premium": profile.linkedin_premium,
        **templates.effective(profile.templates),
    }


@login_required
@require_http_methods(["GET", "POST"])
def settings_page(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    profile = get_profile(user)
    if request.method == "POST" and request.POST.get("action") == "reset":
        Profile.objects.filter(pk=profile.pk).update(templates={})
        messages.success(request, "Your templates are back to the defaults.")
        return redirect("settings")
    if request.method == "POST":
        form = MessageSettingsForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            profile.brief_line = data["brief_line"].strip() or brief.generate(user, profile)
            profile.linkedin_premium = data["linkedin_premium"]
            profile.templates = templates.to_store({k: data[k] for k in templates.KINDS})
            profile.save(
                update_fields=["brief_line", "linkedin_premium", "templates", "updated_at"]
            )
            messages.success(request, "Saved. New messages will use these settings.")
            return redirect("settings")
    else:
        brief.ensure(user, profile)
        form = MessageSettingsForm(initial=_initial(profile))
    context = {
        "form": form,
        "keys": [
            {"guide": guide, "credential": saved, "used_up": saved and own.is_used_up(saved)}
            for guide, saved in (
                (guide, key_services.get(user, provider)) for provider, guide in GUIDES.items()
            )
        ],
        "placeholders": templates.COMMON,
        "email_only": templates.ALLOWED["cold_email_body"][len(templates.COMMON) :],
        **earlybird_card_context(user),
        **reminders_card_context(user),
    }
    return render(request, "outreach/settings.html", context)


# --- The Messages card ---


def messages_context(user: User, job_id: UUID) -> dict[str, Any]:
    """What the card shows: the drafts written with the latest approved resume, and the
    latest application answers for this job."""
    version = latest_approved(user, job_id)
    drafts: dict[str, OutreachDraft] = {}
    if version is not None:
        for draft in OutreachDraft.objects.filter(
            user=user, run_id=version.run_id, kind__in=MESSAGE_KINDS
        ):
            drafts[draft.kind] = draft
        if version.share_token and not version.share_enabled:
            revoked.clean(list(drafts.values()), [version.share_token])
    answers = list(
        OutreachDraft.objects.filter(
            user=user, job_id=job_id, kind=OutreachDraft.Kind.APPLICATION_ANSWER
        ).order_by("-created_at")[:ANSWERS_SHOWN]
    )
    email = drafts.get(OutreachDraft.Kind.COLD_EMAIL)
    gmail_link, email_cut = gmail.fit_gmail("", email.subject, email.body) if email else ("", False)
    note = drafts.get(OutreachDraft.Kind.CONNECTION_NOTE)
    referral = drafts.get(OutreachDraft.Kind.REFERRAL_REQUEST)
    return {
        "approved": version,
        "job_id": job_id,
        # Written to nobody yet ({first_name} is "there"): the card says where the
        # named copies are.
        "unnamed": any(d is not None and "Hi there" in d.body for d in (note, referral, email)),
        "note": note,
        "note_shortened": in_words(list((note.meta or {}).get("shortened") or [])) if note else "",
        "referral": referral,
        "email": email,
        "gmail_url": gmail_link,
        "gmail_cut": email_cut,
        "mailto_url": gmail.mailto_url("", email.subject, email.body) if email else "",
        "answers": answers,
        "answers_form": AnswersForm(),
        "linkedin_note_limit": LINKEDIN_NOTE_LIMIT,
    }


@login_required
@require_GET
def messages_card(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """HTMX partial, reloaded when a run finishes."""
    user_job = get_object_or_404(UserJob, user=_user(request), job_id=job_id)
    return render(
        request, "outreach/_messages.html", messages_context(_user(request), user_job.job_id)
    )


@login_required
@require_POST
def mark_email_sent(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """ "I sent it" on the job's own cold email (to someone the user found themselves):
    the tracker's email channel (spec flow 7, 3.11)."""
    user = _user(request)
    user_job = get_object_or_404(UserJob.objects.select_related("job"), user=user, job_id=job_id)
    context = messages_context(user, user_job.job_id)
    draft = context["email"]
    with transaction.atomic():
        lock_or_404(user.pk, user_job.job_id)
        there = draft is not None and locks.reread(draft, "meta")
        if there and not (draft.meta or {}).get("sent_at"):
            now = datetime.now(UTC)
            draft.meta = {**(draft.meta or {}), "sent_at": now.isoformat()}
            draft.save(update_fields=["meta", "updated_at"])
            tracker.record(
                user,
                user_job.job,
                channel=Application.Channel.EMAIL,
                event=ApplicationEvent.Type.EMAIL_SENT,
                data={"draft_id": str(draft.id)},
                now=now,
            )
    card = render(request, "outreach/_messages.html", context)
    return with_card(request, user_job.job, card)


# --- Application answers ---


def _limit(value: Any, default: int | None, most: int) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if 0 < n <= most else default


def _save_answers(user: User, job_id: UUID, found: list[dict[str, Any]]) -> None:
    rows = []
    for item in found:
        text = str(item.get("answer") or "") if not item.get("insufficient") else ""
        rows.append(
            OutreachDraft(
                user=user,
                job_id=job_id,
                kind=OutreachDraft.Kind.APPLICATION_ANSWER,
                body=text,
                char_count=len(text),
                meta={
                    "question": str(item.get("question") or "")[:500],
                    "insufficient": bool(item.get("insufficient")) or not text,
                    "evidence_ids": [str(i) for i in item.get("evidence_ids") or []][:10],
                    "note": str(item.get("note") or "")[:300],
                    "word_count": len(text.split()),
                    # The limit the question stated ("(150 words)"), else 80 words.
                    "word_limit": _limit(item.get("word_limit"), 80, 300),
                    "char_limit": _limit(item.get("char_limit"), None, 2100),
                },
            )
        )
    with transaction.atomic():
        if still_has(user.pk, job_id):
            OutreachDraft.objects.bulk_create(rows)


def _answer(user: User, job_id: UUID, questions: list[str]) -> str:
    """Draft and save the answers; "" or what to tell the user. Claimed, so a second click
    (or tab) doesn't draft them again on the same few free tries."""
    with locks.held("answers", user.pk, job_id) as ours:
        if not ours:
            return ALREADY_ANSWERING
        now = datetime.now(UTC)
        # The user's own Gemini key pays for its own answers: no daily cap then.
        counted = not own.has_own(user, ApiCredential.Provider.GEMINI)
        if counted and not ratelimit.hit(user, ratelimit.APPLICATION_ANSWERS, now):
            return TOO_MANY_ANSWERS
        try:
            data = ai_client.answer_questions(user.pk, job_id, questions)
        except ai_client.AIServiceError as exc:
            if counted:
                ratelimit.refund(user, ratelimit.APPLICATION_ANSWERS, now)
            return exc.message
        _save_answers(user, job_id, data.get("answers") or [])
    return ""


@login_required
@require_POST
def answers(request: HttpRequest, job_id: UUID) -> HttpResponse:
    """Draft answers to pasted application questions (at most 10 times a day)."""
    user = _user(request)
    user_job = get_object_or_404(UserJob, user=user, job_id=job_id)
    form = AnswersForm(request.POST)
    error = ""
    if form.is_valid():
        error = _answer(user, user_job.job_id, form.cleaned_data["questions"])
        if not error:
            form = AnswersForm()
    context = messages_context(user, user_job.job_id)
    done = not form.is_bound  # the form comes back empty once they're written
    context.update({"answers_form": form, "answers_error": error, "answers_done": done})
    return render(request, "outreach/_answers.html", context)
