# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Applications and what happens to them (spec 3.11).

- "I applied" creates the application with the channels the user ticks. Channels the
  user already used through Shortlist are ticked for them: a connection request marked
  sent (referral) and an email marked sent (email). Those also go into the history,
  dated when they happened.
- Marking a request or an email sent after applying adds the channel and an event.
- The one-tap check ("Any reply?") and the status buttons move the plan along; a reply,
  an interview or an offer is a callback.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks
from shortlist.common.forms import plain_newlines
from shortlist.common.text import printable
from shortlist.emails.models import EmailContact
from shortlist.jobs.mine import still_has
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate
from shortlist.resumes.models import ResumeVersion

from . import plan
from .models import Application, ApplicationEvent

Channel = Application.Channel
Status = Application.Status
Event = ApplicationEvent.Type

# Referrers the user is working with: they count as the referral channel.
ASKED = (
    ReferrerCandidate.Status.REQUEST_SENT,
    ReferrerCandidate.Status.ACCEPTED,
    ReferrerCandidate.Status.MESSAGED,
    ReferrerCandidate.Status.REFERRED,
)
CONNECTED = (
    ReferrerCandidate.Status.ACCEPTED,
    ReferrerCandidate.Status.MESSAGED,
    ReferrerCandidate.Status.REFERRED,
)

# The check page's three answers.
REPLIED, NO_REPLY, REJECTED = "replied", "no_reply", "rejected"
ANSWERS = (REPLIED, NO_REPLY, REJECTED)

# A reply marked and taken back this soon was a wrong tap (the check is one tap): it
# doesn't count as a callback. Later than that, they did reply, and it stays counted.
WRONG_TAP = timedelta(days=1)
SECOND_CLICK = timedelta(minutes=1)

# What a status or an answer is decided from, and changes.
PLAN = ("status", "next_action", "next_action_at", "callback_at")

# What the user can set on the application page.
SETTABLE = (
    Status.APPLIED,  # reopen
    Status.REPLIED,
    Status.INTERVIEW,
    Status.OFFER,
    Status.REJECTED,
    Status.WITHDRAWN,
)
STATUS_EVENTS: dict[str, str] = {
    Status.REPLIED: Event.REPLY,
    Status.INTERVIEW: Event.INTERVIEW,
    Status.OFFER: Event.OFFER,
    Status.REJECTED: Event.REJECTED,
}


@dataclass(frozen=True)
class Fact:
    """Something the user did before (or after) applying, for the history."""

    type: str
    channel: str
    at: datetime
    data: dict[str, Any]


def for_job(user: User, job: Job) -> Application | None:
    return Application.objects.filter(user=user, job=job).first()


def sent_at(draft: OutreachDraft) -> datetime | None:
    """When the user marked this message sent, if they did."""
    value = (draft.meta or {}).get("sent_at")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return draft.created_at


def generic_emails(user: User, job: Job) -> list[OutreachDraft]:
    """The job's own cold emails (written with a resume, to nobody in particular), newest
    first: each run writes one, and the one the user sent may not be the last."""
    return list(
        OutreachDraft.objects.filter(
            user=user,
            job=job,
            kind=OutreachDraft.Kind.COLD_EMAIL,
            candidate_id__isnull=True,
            run__isnull=False,
        ).order_by("-created_at")
    )


def facts(user: User, job: Job) -> list[Fact]:
    """Connection requests and emails the user marked sent for this job."""
    out = []
    asked = ReferrerCandidate.objects.filter(user=user, job=job, status__in=ASKED)
    for person in asked:
        when = person.status_changed_at or person.created_at
        data = {"candidate_id": str(person.id)}
        out.append(Fact(Event.REFERRAL_REQUESTED, Channel.REFERRAL, when, data))
        if person.status in CONNECTED:
            out.append(Fact(Event.REQUEST_ACCEPTED, Channel.REFERRAL, when, data))
    for contact in EmailContact.objects.filter(user=user, job=job, sent_at__isnull=False):
        data = {"contact_id": str(contact.id)}
        out.append(
            Fact(Event.EMAIL_SENT, Channel.EMAIL, contact.sent_at or contact.created_at, data)
        )
    for draft in generic_emails(user, job):
        sent = sent_at(draft)
        if sent is not None:
            out.append(Fact(Event.EMAIL_SENT, Channel.EMAIL, sent, {"draft_id": str(draft.id)}))
    return sorted(out, key=lambda f: f.at)


def suggested_channels(user: User, job: Job) -> list[str]:
    """What to tick on "I applied": the site itself, plus what the user did here."""
    used = {f.channel for f in facts(user, job)}
    return [c for c in Channel.values if c == Channel.COLD_APPLY or c in used]


def clean_channels(values: list[str]) -> list[str]:
    chosen = set(values)
    return [c for c in Channel.values if c in chosen]


def apply(
    user: User,
    job: Job,
    channels: list[str],
    now: datetime | None = None,
    resume: ResumeVersion | None = None,
) -> tuple[Application, bool]:
    """Create the application (once; a second click returns the first). Raises
    UserJob.DoesNotExist if the job was deleted meanwhile."""
    when = now or timezone.now()
    days = plan.days_of(get_profile(user).followup_days)
    step = plan.first(when, days)
    try:
        with transaction.atomic():
            if not still_has(user.pk, job.pk):
                raise UserJob.DoesNotExist
            application = Application.objects.create(
                user=user,
                job=job,
                resume_version=resume,
                applied_at=when,
                channels=clean_channels(channels),
                next_action=step.action,
                next_action_at=step.at,
            )
            events = [
                ApplicationEvent(
                    application=application,
                    type=Event.APPLIED,
                    channel=Channel.COLD_APPLY if Channel.COLD_APPLY in channels else "",
                    created_at=when,
                )
            ]
            events += [
                ApplicationEvent(
                    application=application,
                    type=f.type,
                    channel=f.channel,
                    data=f.data,
                    created_at=f.at,
                )
                for f in facts(user, job)
            ]
            ApplicationEvent.objects.bulk_create(events)
            UserJob.objects.filter(user=user, job=job).update(status=UserJob.Status.APPLIED)
    except IntegrityError:  # a double click: the first one made it
        existing = for_job(user, job)
        if existing is None:
            raise
        return existing, False
    return application, True


def record(
    user: User,
    job: Job,
    *,
    channel: str,
    event: str,
    data: dict[str, Any],
    now: datetime | None = None,
) -> bool:
    """After applying: add the channel and the event. False if there's no application
    yet (it's picked up from the request or contact when the user applies)."""
    application = for_job(user, job)
    if application is None:
        return False
    with transaction.atomic():
        locks.reread(application, "channels")
        if channel and channel not in application.channels:
            application.channels = clean_channels([*application.channels, channel])
            application.save(update_fields=["channels"])
            data = {**data, "added_channel": True}  # for unrecord()
        ApplicationEvent.objects.create(
            application=application,
            type=event,
            channel=channel,
            data=data,
            created_at=now or timezone.now(),
        )
    return True


def unrecord(user: User, job: Job, *, events: Collection[str], data: dict[str, Any]) -> None:
    """ "Undo": these events leave the history, and so does a channel that only they
    brought (one the user ticked themselves stays)."""
    application = for_job(user, job)
    if application is None or not events:
        return
    about = {f"data__{key}": value for key, value in data.items()}
    with transaction.atomic():
        locks.reread(application, "channels")
        found = list(application.events.filter(type__in=events, **about))
        brought = {e.channel for e in found if (e.data or {}).get("added_channel")}
        application.events.filter(pk__in=[e.pk for e in found]).delete()
        gone = {c for c in brought if not application.events.filter(channel=c).exists()}
        if gone:
            set_channels(application, [c for c in application.channels if c not in gone])


def has_event(user: User, job: Job, *, event: str, data: dict[str, Any]) -> bool:
    about = {f"data__{key}": value for key, value in data.items()}
    return ApplicationEvent.objects.filter(
        application__user=user, application__job=job, type=event, **about
    ).exists()


def set_channels(application: Application, channels: list[str]) -> None:
    application.channels = clean_channels(channels)
    application.save(update_fields=["channels"])


def set_notes(application: Application, notes: str) -> None:
    application.notes = plain_newlines(printable(notes)).strip()[:2000]
    application.save(update_fields=["notes"])


def _callback(application: Application, now: datetime) -> None:
    if application.callback_at is None:
        application.callback_at = now


def answer_check(application: Application, answer: str, now: datetime | None = None) -> bool:
    """The one-tap check. "No reply yet" keeps the plan going (the follow-up comes on
    day 7); the other two end it."""
    if answer not in ANSWERS:
        return False
    when = now or timezone.now()
    with transaction.atomic():
        if not locks.reread(application, *PLAN) or _just_said(application, answer, when):
            return True
        ApplicationEvent.objects.create(
            application=application,
            type=Event.CHECK_ANSWERED,
            data={"answer": answer},
            created_at=when,
        )
        if not application.is_open:
            _late_answer(application, answer, when)
            return True
        if answer == NO_REPLY:
            if application.next_action == Application.Action.CHECK:
                days = plan.days_of(get_profile(application.user).followup_days)
                step = plan.after(Application.Action.CHECK, application.applied_at, days)
                application.next_action = step.action if step else ""
                application.next_action_at = step.at if step else None
                application.save(update_fields=["next_action", "next_action_at"])
            return True
        status = Status.REPLIED if answer == REPLIED else Status.REJECTED
        _set(application, status, when)
    return True


def _just_said(application: Application, answer: str, now: datetime) -> bool:
    """The same answer moments ago: a second click, not news."""
    last = (
        application.events.filter(type=Event.CHECK_ANSWERED, created_at__gt=now - SECOND_CLICK)
        .order_by("-created_at")
        .first()
    )
    return last is not None and (last.data or {}).get("answer") == answer


def _late_answer(application: Application, answer: str, now: datetime) -> None:
    """An answer to an old "Any reply?" once the application is decided. News counts: a
    reply after day 21 closed it, or a rejection after a reply. A plain "they replied"
    adds nothing to an interview, an offer or a rejection."""
    if answer == REPLIED and application.status in (Status.NO_RESPONSE, Status.WITHDRAWN):
        _set(application, Status.REPLIED, now)
    elif answer == REJECTED and application.status != Status.REJECTED:
        _set(application, Status.REJECTED, now)


def _set(application: Application, status: str, now: datetime) -> None:
    """Any status the user sets ends the automatic steps. Reopening ("applied") picks
    them up at the next one still to come: a wrong tap mustn't cost the follow-ups."""
    step = None
    if status == Status.APPLIED:
        days = plan.days_of(get_profile(application.user).followup_days)
        step = plan.upcoming(application.applied_at, now, days)
        replied = application.callback_at if application.status in Application.CALLBACKS else None
        if replied is not None and now - replied < WRONG_TAP:
            application.callback_at = None
    application.status = status
    application.next_action = step.action if step else ""
    application.next_action_at = step.at if step else None
    if status in Application.CALLBACKS:
        _callback(application, now)
    application.save(update_fields=["status", "next_action", "next_action_at", "callback_at"])
    event = STATUS_EVENTS.get(status)
    if event:
        ApplicationEvent.objects.create(application=application, type=event, created_at=now)


def set_status(application: Application, status: str, now: datetime | None = None) -> bool:
    if status not in SETTABLE:
        return False
    with transaction.atomic():
        if locks.reread(application, *PLAN) and status != application.status:
            _set(application, status, now or timezone.now())
    return True


def timeline(application: Application) -> list[ApplicationEvent]:
    return list(application.events.order_by("created_at", "id"))


def pending_requests(application: Application) -> list[ReferrerCandidate]:
    """Connection requests still not accepted (the day-21 reminder lists them)."""
    return list(
        ReferrerCandidate.objects.filter(
            user_id=application.user_id,
            job_id=application.job_id,
            status=ReferrerCandidate.Status.REQUEST_SENT,
        ).order_by("rank")
    )


def mine(user: User, application_id: UUID) -> Application | None:
    return Application.objects.select_related("job").filter(user=user, pk=application_id).first()
