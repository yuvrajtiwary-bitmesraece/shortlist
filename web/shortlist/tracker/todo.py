# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What's waiting on the user right now, for the home page and the Jobs inbox.

Worked out on each visit from the tables, so it needs no schedule: a resume waiting for
review, an application prepared but not sent (an approved resume, no "I applied"), and
tracked applications whose next step is due (the day-5 check, the day-7 and day-14
follow-ups, the day-21 close). The daily task still does the work behind those steps
(writing follow-ups, notifications); this list makes sure nothing waits unseen.

That task runs at 10:15 and moves each application on to its next step, before the
reminders go out at 10:45. So a step isn't over for the user when it's over for the
task: a check stays here until it's answered (or the first follow-up is due), and a
follow-up until it's marked sent (or the next one takes its place).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse

from shortlist.jobs.models import Job, UserJob
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.services import get_profile
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import Run

from . import followups, plan
from .models import Application, ApplicationEvent
from .plan import day_number

FOLLOWUPS = (Application.Action.FOLLOWUP1, Application.Action.FOLLOWUP2)
MAX_SHOWN = 6
LOOKED_AT = 50  # rows read per kind; nobody has that many waiting
# Each to-do shows a job's title and company, never its post (up to 12 KB) or what the
# parser read from it, and a resume's dates, never its content: up to 150 rows were
# read whole on every jobs page (delta 2026-12-09). What a row lacks loads once for all.
JOB_TEXT = ("job__description", "job__parsed")


@dataclass(frozen=True)
class Todo:
    kind: str  # review | apply | check | followup | close
    title: str
    detail: str
    url: str
    since: datetime  # when it started waiting: oldest first
    key: str = ""  # the same thing keeps the same key, so reminders can tell what's new


def _company(job: Job) -> str:
    return job.display_company or job.display_title


def _ago(since: datetime, now: datetime) -> str:
    days = day_number(since, now)
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago"


def _reviews(user: Any, now: datetime) -> list[Todo]:
    """The latest run of each job, when it's waiting for the user (the resume review or
    a deal-breaker question), however many runs came since for other jobs. Not once
    they've applied since: there's nothing left to prepare."""
    mine = Run.objects.filter(user=user, kind=Run.Kind.APPLICATION)
    later = mine.filter(job=OuterRef("job"), created_at__gt=OuterRef("created_at"))
    applied = Application.objects.filter(
        user=user, job=OuterRef("job"), applied_at__gte=OuterRef("created_at")
    )
    runs = (
        mine.filter(~Exists(later), ~Exists(applied), status=Run.Status.AWAITING_INPUT)
        .select_related("job")
        .defer(*JOB_TEXT)
        .fetch_mode(models.FETCH_PEERS)
        .order_by("created_at")[:LOOKED_AT]
    )
    return [
        Todo(
            "review",
            f"Review your resume for {_company(run.job)}",
            f"{run.job.display_title} · waiting since {_ago(run.created_at, now)}",
            reverse("job_detail", args=[run.job_id]),
            run.created_at,
            f"review:{run.id}",
        )
        for run in runs
    ]


def _unsent(user: Any, now: datetime) -> list[Todo]:
    """Jobs with an approved resume that the user hasn't marked as applied, still open."""
    mine = UserJob.objects.filter(user=user).values("job_id")
    tracked = Application.objects.filter(user=user).values("job_id")
    versions = (
        ResumeVersion.objects.filter(
            user=user, status=ResumeVersion.Status.APPROVED, job_id__in=mine
        )
        .exclude(job_id__in=tracked)
        .filter(job__closed_at__isnull=True)
        .select_related("job")
        .defer("content", "verification", "critic", *JOB_TEXT)
        .fetch_mode(models.FETCH_PEERS)
        .order_by("-approved_at")[:LOOKED_AT]
    )
    seen: set[Any] = set()
    out = []
    for version in versions:
        if version.job_id in seen:
            continue
        seen.add(version.job_id)
        ready = version.approved_at or version.created_at
        out.append(
            Todo(
                "apply",
                f"Apply to {_company(version.job)}",
                f"{version.job.display_title} · ready {_ago(ready, now)}. "
                "Send it, then tap “I applied”.",
                reverse("job_detail", args=[version.job_id]),
                ready,
                f"apply:{version.job_id}",
            )
        )
    return out


def _to_send(user: Any) -> dict[str, OutreachDraft]:
    """Follow-ups written and not yet marked sent: one per application, by its id."""
    drafts = (
        OutreachDraft.objects.filter(user=user, kind__in=followups.KINDS)
        .exclude(meta__has_key="sent_at")
        .only("meta", "candidate_id", "created_at")
        .order_by("-created_at")[:LOOKED_AT]
    )
    wanted = followups.still_wanted(user.pk, list(drafts))
    return {str((d.meta or {}).get("application_id")): d for d in wanted}


def _answered(applications: list[Application]) -> set[Any]:
    """Which of these already had their "Any reply?" answered."""
    if not applications:
        return set()
    events = ApplicationEvent.objects.filter(
        application__in=applications, type=ApplicationEvent.Type.CHECK_ANSWERED
    )
    return set(events.values_list("application_id", flat=True))


def _due(user: Any, now: datetime) -> list[Todo]:
    """Tracked applications with a step for the user to take."""
    to_send = _to_send(user)
    found = list(
        Application.objects.filter(
            Q(next_action_at__lte=now)
            | Q(next_action=Application.Action.FOLLOWUP1)  # its check may be unanswered
            | Q(pk__in=list(to_send)),
            user=user,
            status=Application.Status.APPLIED,
            next_action__in=Application.Action.values,
        )
        .select_related("job")
        .defer("notes", *JOB_TEXT)
        .fetch_mode(models.FETCH_PEERS)
        .order_by("next_action_at")[:LOOKED_AT]
    )
    asked = [a for a in found if a.next_action_at and a.next_action_at > now]
    asked = [a for a in asked if a.next_action == Application.Action.FOLLOWUP1]
    answered = _answered(asked)
    people = followups.targets_of([a for a in found if a.next_action in FOLLOWUPS])
    out = []
    for application in found:
        company = _company(application.job)
        day = day_number(application.applied_at, now)
        since = application.next_action_at or application.applied_at
        detail_url = reverse("application", args=[application.id])
        action = str(application.next_action)
        if since > now:  # the daily task has moved it on: what did it leave to do?
            draft = to_send.get(str(application.id))
            if draft is not None:
                second = (draft.meta or {}).get("round") == 2
                action = Application.Action.FOLLOWUP2 if second else Application.Action.FOLLOWUP1
                since = draft.created_at
            elif application in asked and application.pk not in answered:
                days = plan.days_of(get_profile(user).followup_days)
                action = Application.Action.CHECK
                since = plan.due(application.applied_at, days["check"])
                if since > now:
                    continue  # the user made the days longer since
            else:
                continue
        elif action in FOLLOWUPS and not people[application.pk]:
            continue  # nobody to write to: the daily task just moves it on
        if action == Application.Action.CHECK:
            out.append(
                Todo(
                    "check",
                    f"Any reply from {company}?",
                    f"Applied {_ago(application.applied_at, now)}. One tap to say.",
                    reverse("application_check", args=[application.id]),
                    since,
                    f"check:{application.id}",
                )
            )
        elif action in FOLLOWUPS:
            out.append(
                Todo(
                    "followup",
                    f"Follow up with {company}",
                    f"Day {day} since you applied: a short, polite nudge.",
                    detail_url,
                    since,
                    f"{action}:{application.id}",
                )
            )
        else:
            out.append(
                Todo(
                    "close",
                    f"Close {company}",
                    f"No reply in {day} days: mark it and move on.",
                    detail_url,
                    since,
                    f"close:{application.id}",
                )
            )
    return out


def waiting(user: Any, now: datetime) -> list[Todo]:
    """Everything waiting on the user, oldest first."""
    items = [*_reviews(user, now), *_unsent(user, now), *_due(user, now)]
    items.sort(key=lambda t: t.since)
    return items


def for_user(user: Any, now: datetime) -> tuple[list[Todo], int]:
    """The oldest waiting items first (at most MAX_SHOWN), and how many there are."""
    items = waiting(user, now)
    return items[:MAX_SHOWN], len(items)
