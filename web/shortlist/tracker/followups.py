# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The daily follow-up pass (spec 3.11), 10:15 IST.

For each open application whose next step is due:
- check (day 5): "Any reply from {company}?" → the one-tap check page;
- followup1, followup2 (days 7 and 14): follow-ups for the people the user reached (an
  email to each person they emailed, a LinkedIn message to each referrer who accepted)
  → "Follow-up ready";
- close (day 21): "No response", plus a reminder to withdraw connection requests still
  pending.

These rules ("collect due items → decide by rules") live here, next to the tracker's
tables; the AI service's follow-up graph writes the words (`/v1/followups/draft`). One
step per application per pass, so a site that missed a few days catches up gently. A
step whose follow-ups couldn't be written stays due and is tried again the next pass.

The AI service takes seconds to write them, so they're asked for under a claim
(common/locks.py) with no transaction open: the application's row isn't locked
meanwhile, so the user's own changes don't wait, and no pooled connection is held. The
step itself is then taken in one short transaction, if the application is still where
it was.
"""

import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Case, Q, QuerySet, When

from shortlist.accounts.demo import DEMO_EMAIL
from shortlist.common import locks
from shortlist.common.db import drop_if_broken
from shortlist.emails.models import EmailContact
from shortlist.jobs.mine import still_has
from shortlist.outreach import personal
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.services import get_profile
from shortlist.referrers.models import ReferrerCandidate
from shortlist.referrers.ranking import first_name
from shortlist.runs import ai_client

from . import notify, plan, services
from .models import Application, ApplicationEvent

logger = logging.getLogger(__name__)

EMAIL = "email"
LINKEDIN = "linkedin"
MAX_PER_CHANNEL = 5
KINDS = (OutreachDraft.Kind.FOLLOWUP_EMAIL, OutreachDraft.Kind.FOLLOWUP_LINKEDIN)
Action = Application.Action
Key = tuple[UUID, UUID]  # a user and a job: an EarlyBird job is shared


@dataclass(frozen=True)
class Target:
    """Someone to follow up with. Without a person (the user ticked a channel but didn't
    mark anyone here), the follow-up greets "there" and the user picks who gets it. When
    the people they marked can't be reached (the email bounced, they left the company, the
    connection request isn't accepted), there's nobody: a follow-up would be written to no
    one."""

    id: UUID  # what the AI service echoes back
    channel: str  # email | linkedin
    first_name: str
    contact: EmailContact | None = None
    candidate: ReferrerCandidate | None = None


@dataclass(frozen=True)
class Pass:
    done: int
    failed: int
    more: bool


def targets(application: Application) -> list[Target]:
    return targets_of([application])[application.id]


def targets_of(applications: Sequence[Application]) -> dict[UUID, list[Target]]:
    """Who each application's follow-ups go to, by its id: at most three queries, however
    many there are (the lists ask for every waiting one)."""
    by_email = [a for a in applications if Application.Channel.EMAIL in a.channels]
    by_referral = [a for a in applications if Application.Channel.REFERRAL in a.channels]
    marked: dict[Key, list[EmailContact]] = defaultdict(list)
    asked: dict[Key, list[ReferrerCandidate]] = defaultdict(list)
    if by_email:
        contacts = EmailContact.objects.filter(**_theirs(by_email), sent_at__isnull=False)
        for c in contacts.select_related("candidate").order_by("sent_at"):
            marked[c.user_id, c.job_id].append(c)
    if by_referral:
        # Someone asked who has left since is still who was asked: without them, the
        # follow-up would be written to nobody in particular.
        was_asked = Q(status__in=services.ASKED) | Q(before_left__in=services.ASKED)
        people = ReferrerCandidate.objects.filter(was_asked, **_theirs(by_referral))
        for p in people.order_by("rank"):
            asked[p.user_id, p.job_id].append(p)
    sent = {key: [c for c in found if _reads_it(c)] for key, found in marked.items()}
    unread = [a for a in by_email if marked.get(_key(a)) and not sent[_key(a)]]
    generic: set[Key] = set()  # sent the job's own cold email, to someone they found
    if unread:
        drafts = OutreachDraft.objects.filter(
            **_theirs(unread),
            kind=OutreachDraft.Kind.COLD_EMAIL,
            candidate_id__isnull=True,
            run__isnull=False,
            meta__has_key="sent_at",
        )
        generic = set(drafts.values_list("user_id", "job_id"))
    out: dict[UUID, list[Target]] = {}
    for a in applications:
        key, found = _key(a), out.setdefault(a.id, [])
        if Application.Channel.EMAIL in a.channels:
            found += [
                Target(c.id, EMAIL, first_name(c.full_name), contact=c)
                for c in sent.get(key, [])[:MAX_PER_CHANNEL]
            ]
            if key not in marked or key in generic:
                found.append(Target(uuid.uuid5(a.id, EMAIL), EMAIL, ""))
        if Application.Channel.REFERRAL in a.channels:
            connected = [p for p in asked.get(key, []) if p.status in services.CONNECTED]
            found += [
                Target(p.id, LINKEDIN, first_name(p.full_name), candidate=p)
                for p in connected[:MAX_PER_CHANNEL]
            ]
            if key not in asked:
                found.append(Target(uuid.uuid5(a.id, LINKEDIN), LINKEDIN, ""))
    return out


def _key(application: Application) -> Key:
    return application.user_id, application.job_id


def _theirs(applications: Sequence[Application]) -> dict[str, Any]:
    return {
        "user_id__in": {a.user_id for a in applications},
        "job_id__in": {a.job_id for a in applications},
    }


def _reads_it(contact: EmailContact) -> bool:
    """Whether a second email would reach them where they work."""
    left = contact.candidate and contact.candidate.status == ReferrerCandidate.Status.LEFT
    return contact.outcome != EmailContact.Outcome.BOUNCED and not left


def _sent_generic(application: Application) -> OutreachDraft | None:
    """The job's own cold email, if the user marked it sent (to someone they found)."""
    emails = services.generic_emails(application.user, application.job)
    return next((d for d in emails if services.sent_at(d) is not None), None)


def _subject(application: Application, target: Target) -> str:
    """ "Re:" and the subject of the email they got, so it reads as a reply."""
    sent: OutreachDraft | None = None
    if target.contact is not None:
        sent = personal.email_drafts(application.user, application.job, [target.contact.id]).get(
            target.contact.id
        )
    else:
        written = services.generic_emails(application.user, application.job)
        sent = _sent_generic(application) or (written[0] if written else None)
    if sent is not None and sent.subject:
        return ("Re: " + sent.subject.removeprefix("Re: "))[:300]
    role = application.job.display_title
    return f"Following up: {role} application"[:300]


def ask(application: Application, round_: int, found: list[Target]) -> list[OutreachDraft] | None:
    """The AI service's follow-ups for these people, not yet saved. None if it couldn't
    write one for each of them (they're tried again next pass)."""
    people = [{"id": str(t.id), "first_name": t.first_name} for t in found]
    try:
        data = ai_client.followups(application.user_id, application.job_id, round_, people)
    except ai_client.AIServiceError as exc:
        logger.warning("followups not written status=%s", exc.status)
        return None
    by_id = {str(d.get("id")): d for d in data.get("drafts") or [] if isinstance(d, dict)}
    rows = []
    for t in found:
        body = str((by_id.get(str(t.id)) or {}).get("body") or "").strip()
        if not body:
            continue
        email = t.channel == EMAIL
        rows.append(
            OutreachDraft(
                user_id=application.user_id,
                job_id=application.job_id,
                kind=OutreachDraft.Kind.FOLLOWUP_EMAIL
                if email
                else OutreachDraft.Kind.FOLLOWUP_LINKEDIN,
                candidate_id=t.candidate.id if t.candidate else None,
                subject=_subject(application, t) if email else "",
                body=body,
                char_count=len(body),
                meta={
                    "application_id": str(application.id),
                    "round": round_,
                    "target": str(t.id),
                    "contact_id": str(t.contact.id) if t.contact else None,
                    "source": str(data.get("source") or ""),
                },
            )
        )
    return rows if len(rows) == len(found) else None


def keep(application: Application, rows: list[OutreachDraft]) -> None:
    """Save this round's follow-ups in place of the last round's."""
    with transaction.atomic():
        OutreachDraft.objects.filter(
            user_id=application.user_id, job_id=application.job_id, kind__in=KINDS
        ).delete()
        OutreachDraft.objects.bulk_create(rows)


def drafts_for(application: Application) -> list[OutreachDraft]:
    found = OutreachDraft.objects.filter(
        user_id=application.user_id,
        job_id=application.job_id,
        kind__in=KINDS,
        meta__application_id=str(application.id),
    )
    return still_wanted(application.user_id, list(found.order_by("kind", "created_at")))


def still_wanted(user_id: UUID, drafts: list[OutreachDraft]) -> list[OutreachDraft]:
    """Without the unsent follow-ups to people the user can't write to any more: since it
    was written, their first email bounced or wasn't sent after all, or they left the
    company (the nightly clean-up removes them later). Undoing that brings it back."""
    emailed = {d.id: str((d.meta or {}).get("contact_id") or "") for d in drafts}
    contact_ids = [c for c in emailed.values() if c]
    candidate_ids = [d.candidate_id for d in drafts if d.candidate_id]
    reachable: set[str] = set()
    if contact_ids:
        contacts = EmailContact.objects.filter(
            user_id=user_id, id__in=contact_ids, sent_at__isnull=False
        ).select_related("candidate")
        reachable |= {str(c.id) for c in contacts if _reads_it(c)}
    if candidate_ids:
        people = ReferrerCandidate.objects.filter(
            user_id=user_id, id__in=candidate_ids, status__in=services.CONNECTED
        )
        reachable |= {str(pk) for pk in people.values_list("id", flat=True)}
    return [
        d
        for d in drafts
        if (d.meta or {}).get("sent_at")
        or {emailed[d.id], str(d.candidate_id or "")} - {""} <= reachable
    ]


def _names(application: Application) -> tuple[str, str]:
    job = application.job
    return job.display_company or "the company", job.display_title


def _check(application: Application) -> None:
    company, role = _names(application)
    notify.send(
        application.user_id,
        "check",
        f"Any reply from {company} about the {role} role? One tap tells us.",
        f"/applications/{application.id}/check",
    )


def _round(action: str) -> int:
    return 1 if action == Action.FOLLOWUP1 else 2


def _followup_ready(application: Application, round_: int, rows: list[OutreachDraft]) -> None:
    keep(application, rows)
    company, _ = _names(application)
    last = "last " if round_ == 2 else ""
    notify.send(
        application.user_id,
        "followup_ready",
        f"Your {last}follow-up for {company} is ready to send.",
        f"/applications/{application.id}#followups",
    )


def _close(application: Application, days: dict[str, int]) -> None:
    company, _ = _names(application)
    text = (
        f"No reply from {company} in {days['close']} days, so it's marked “No response”. "
        "You can reopen it anytime."
    )
    pending = services.pending_requests(application)
    if pending:
        n = len(pending)
        text += (
            f" {n} LinkedIn connection request{'s' if n != 1 else ''} for it "
            f"{'are' if n != 1 else 'is'} still pending: you might withdraw "
            f"{'them' if n != 1 else 'it'}."
        )
        ApplicationEvent.objects.create(
            application=application,
            type=ApplicationEvent.Type.WITHDRAW_REMINDER,
            channel=Application.Channel.REFERRAL,
            data={"candidate_ids": [str(p.id) for p in pending]},
        )
    application.status = Application.Status.NO_RESPONSE
    notify.send(application.user_id, "closed", text, f"/applications/{application.id}")


def _due_now(application_id: UUID, now: datetime) -> "QuerySet[Application]":
    return Application.objects.select_related("job", "user").filter(
        pk=application_id,
        status=Application.Status.APPLIED,
        next_action__in=Application.Action.values,
        next_action_at__lte=now,
    )


def process(application_id: UUID, now: datetime) -> bool:
    """Take one application's due step. True when it's done (or someone else did it)."""
    with locks.held("followups", application_id) as ours:
        if not ours:
            return True
        application = _due_now(application_id, now).first()
        if application is None:
            return True
        action = str(application.next_action)
        rows: list[OutreachDraft] = []
        if action in (Action.FOLLOWUP1, Action.FOLLOWUP2):
            found = targets(application)  # none: applied on the site only, nothing to write
            asked = ask(application, _round(action), found) if found else []
            if asked is None:
                return False
            rows = asked
        with transaction.atomic():
            if not still_has(application.user_id, application.job_id):
                return True  # the job was deleted meanwhile
            application = (
                _due_now(application_id, now)
                .select_for_update(of=("self",))
                .filter(next_action=action)
                .first()
            )
            if application is None:
                return True  # the user moved it on while the words were written
            days = plan.days_of(get_profile(application.user).followup_days)
            if action == Action.CHECK:
                _check(application)
            elif rows:
                _followup_ready(application, _round(action), rows)
            elif action == Action.CLOSE:
                _close(application, days)
            step = plan.after(action, application.applied_at, days)
            application.next_action = step.action if step else ""
            application.next_action_at = step.at if step else None
            application.save(update_fields=["status", "next_action", "next_action_at"])
    return True


def due(now: datetime, limit: int) -> list[UUID]:
    """Applications with a step to take, except the demo's: nothing is written for it.
    Checks and closes first: they take no time, and waited behind follow-ups while the
    AI service was slow."""
    slow = Case(When(next_action__in=(Action.FOLLOWUP1, Action.FOLLOWUP2), then=1), default=0)
    return list(
        Application.objects.filter(
            status=Application.Status.APPLIED,
            next_action__in=Application.Action.values,
            next_action_at__lte=now,
        )
        .exclude(user__email=DEMO_EMAIL)
        .order_by(slow, "next_action_at")
        .values_list("id", flat=True)[:limit]
    )


def run_due(now: datetime, *, limit: int = 200, deadline: float | None = None) -> Pass:
    """Work through what's due by `now`, stopping at `limit` or the monotonic `deadline`
    (the caller hands the rest to a fresh task)."""
    ids = due(now, limit + 1)
    more = len(ids) > limit
    done = failed = 0
    for application_id in ids[:limit]:
        if deadline is not None and time.monotonic() > deadline:
            more = True
            break
        try:
            ok = process(application_id, now)
        except Exception:  # one application's trouble isn't everyone's
            logger.exception("follow-up step failed application_id=%s", application_id)
            drop_if_broken()
            ok = False
        done, failed = done + ok, failed + (not ok)
    return Pass(done, failed, more)


def summary(result: Pass) -> dict[str, Any]:
    return {"done": result.done, "failed": result.failed, "more": result.more}
