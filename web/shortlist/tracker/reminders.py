# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Daily reminders (delta 2026-12-09): when something is waiting on the user (the
"Waiting on you" list, todo.py), a notification on each browser that turned them on and
one email, once a day around 11:00 IST, after the follow-up pass has written that day's
follow-ups.

Not every day: only when something new is waiting since the last reminder, or every
three days while something that started waiting in the last two weeks is still there.
Nothing waiting, nothing sent. Emails go through a Gmail account made for Shortlist
(REMINDER_EMAIL_*); each one has a one-click way to stop them.
"""

import logging
import smtplib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.db import connection as database
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.demo import DEMO_EMAIL
from shortlist.accounts.models import User
from shortlist.jobs.models import UserJob
from shortlist.profiles.models import Profile
from shortlist.referrers.ranking import first_name

from . import todo, webpush
from .models import PushSubscription, Reminders
from .todo import Todo

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

# Every three days. The cron comes at any minute of its hour, so a full 72 hours was
# often a few minutes short on day 3, and the reminder came on day 4.
REPEAT_AFTER = timedelta(days=3) - timedelta(hours=4)
FRESH_FOR = timedelta(days=14)
MIN_GAP = timedelta(hours=20)  # one a day, even if the pass runs twice
MAX_PUSH_FAILURES = 5  # in a row, then the subscription is dropped
MAX_DEVICES = 10
SHOWN_IN_EMAIL = 8
STOP_SALT = "shortlist.reminders.stop"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587


def email_available() -> bool:
    return bool(settings.REMINDER_EMAIL_ADDRESS and settings.REMINDER_EMAIL_APP_PASSWORD)


def state_for(user: Any) -> Reminders:
    state, _ = Reminders.objects.get_or_create(user=user)
    return state


# --- When ---


def should_send(
    items: Sequence[Todo], last_keys: Sequence[str], last_sent_at: datetime | None, now: datetime
) -> bool:
    if not items:
        return False
    if last_sent_at is not None and now - last_sent_at < MIN_GAP:
        return False
    if {t.key for t in items} - set(last_keys):
        return True  # something new
    if last_sent_at is None:
        return True
    stale = now - last_sent_at >= REPEAT_AFTER
    return stale and any(now - t.since <= FRESH_FOR for t in items)


# --- What ---


def headline(items: Sequence[Todo]) -> str:
    count = len(items)
    return "1 thing is waiting on you" if count == 1 else f"{count} things are waiting on you"


def push_message(items: Sequence[Todo]) -> webpush.Message:
    titles = [t.title for t in items[:3]]
    rest = len(items) - len(titles)
    body = " · ".join(titles) + (f" · and {rest} more" if rest else "")
    url = items[0].url if len(items) == 1 else "/"
    return webpush.Message(f"Shortlist: {headline(items).lower()}", body, url)


def _absolute(path: str) -> str:
    return settings.WEB_BASE_URL.rstrip("/") + path


def stop_url(user: Any) -> str:
    token = signing.dumps(str(user.pk), salt=STOP_SALT, compress=True)
    return _absolute(reverse("reminders_stop", args=[token]))


def user_for_stop(token: str) -> User | None:
    try:
        pk = signing.loads(token, salt=STOP_SALT)
    except signing.BadSignature:
        return None
    return User.objects.filter(pk=pk).first()


def _first_name(user: Any) -> str:
    profile = Profile.objects.filter(user=user).only("full_name").first()
    return first_name((profile.full_name if profile else "") or user.first_name or "")


def email_message(
    user: Any, items: Sequence[Todo], *, test: bool = False, name: str | None = None
) -> EmailMultiAlternatives:
    stop = stop_url(user)
    title = headline(items) if items else "Nothing is waiting on you"
    context = {
        "name": _first_name(user) if name is None else name,
        "headline": title,
        "items": [
            {"title": t.title, "detail": t.detail, "url": _absolute(t.url)}
            for t in items[:SHOWN_IN_EMAIL]
        ],
        "more": max(0, len(items) - SHOWN_IN_EMAIL),
        "home": _absolute("/"),
        "settings": _absolute(reverse("settings")),
        "stop": stop,
        "test": test,
    }
    subject = ("Test: " if test else "") + title
    message = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string("tracker/email/reminder.txt", context),
        from_email=f"Shortlist Reminders <{settings.REMINDER_EMAIL_ADDRESS}>",
        to=[user.email],
        headers={
            "List-Unsubscribe": f"<{stop}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    message.attach_alternative(
        render_to_string("tracker/email/reminder.html", context), "text/html"
    )
    return message


def connection() -> BaseEmailBackend:
    return get_connection(
        settings.REMINDER_EMAIL_BACKEND,
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=settings.REMINDER_EMAIL_ADDRESS,
        password=settings.REMINDER_EMAIL_APP_PASSWORD.replace(
            " ", ""
        ),  # Google shows it in groups of 4
        use_tls=True,
        timeout=15,
    )


# --- Sending ---


def push_to(user: Any, message: webpush.Message, client: "httpx.Client", now: datetime) -> int:
    """Send to each of the user's browsers; drop the ones that are gone."""
    sent = 0
    for sub in PushSubscription.objects.filter(user=user):
        result = webpush.send(client, sub.endpoint, sub.p256dh, sub.auth, message)
        if result == webpush.SENT:
            sent += 1
            PushSubscription.objects.filter(pk=sub.pk).update(failures=0, last_sent_at=now)
        elif result == webpush.GONE or sub.failures + 1 >= MAX_PUSH_FAILURES:
            sub.delete()
        else:
            PushSubscription.objects.filter(pk=sub.pk).update(failures=sub.failures + 1)
    return sent


def send_test_push(user: Any) -> int:
    import httpx

    message = webpush.Message(
        "Shortlist: notifications are on",
        "This is how a reminder looks. You'll get one when something new is waiting on you.",
        "/",
        tag="shortlist-test",
    )
    with httpx.Client() as client:
        return push_to(user, message, client, timezone.now())


def send_test_email(user: Any) -> bool:
    items = todo.waiting(user, timezone.now())
    try:
        return connection().send_messages([email_message(user, items, test=True)]) == 1
    except (smtplib.SMTPException, OSError) as error:
        logger.warning("test reminder email failed: %s", type(error).__name__)
        return False


@dataclass(frozen=True)
class Pass:
    reminded: int
    pushed: int
    emailed: int
    failed: int
    more: bool


def _candidates() -> Any:
    with_jobs = UserJob.objects.values("user_id")
    return (
        User.objects.filter(is_active=True, pk__in=with_jobs)
        .exclude(email=DEMO_EMAIL)
        .order_by("pk")
    )


def _claim(state: Reminders, previous: datetime | None, now: datetime) -> bool:
    """Take this person's reminder for this pass: only if nobody sent one since we read."""
    taken = Reminders.objects.filter(pk=state.pk, last_sent_at=previous).update(last_sent_at=now)
    return taken == 1


def _hang_up(mail: BaseEmailBackend) -> None:
    try:
        mail.close()
    except (smtplib.SMTPException, OSError):
        logger.warning("reminder emails: closing the connection failed")


def run_daily(now: datetime, deadline: float) -> Pass:
    """One pass over everyone with a job (delta 2026-12-09): one sign-in to Gmail for
    the whole pass, not one per email (a dropped connection is opened again for the
    next one), and nothing is worked out for someone with nowhere to send it."""
    import httpx

    reminded = pushed = emailed = failed = 0
    can_push, can_email = webpush.available(), email_available()
    email_cap = int(settings.REMINDER_EMAILS_PER_DAY)
    mail = connection() if can_email else None
    try:
        with httpx.Client() as client:
            for user in _candidates().iterator():
                if time.monotonic() > deadline:
                    return Pass(reminded, pushed, emailed, failed, more=True)
                try:
                    state = state_for(user)
                    by_email = (
                        mail is not None
                        and state.email
                        and bool(user.email)
                        and emailed < email_cap
                    )
                    by_push = can_push and PushSubscription.objects.filter(user=user).exists()
                    if not by_email and not by_push:
                        continue
                    items = todo.waiting(user, now)
                    if not should_send(items, state.last_keys, state.last_sent_at, now):
                        continue
                    # A second pass running alongside this one (a cron delivered twice, a
                    # re-run) finds the row already taken and moves on: one reminder each.
                    previous = state.last_sent_at
                    if not _claim(state, previous, now):
                        continue
                    reached = 0
                    if by_push:
                        count = push_to(user, push_message(items), client, now)
                        pushed += count
                        reached += count
                    if by_email and mail is not None:
                        try:
                            mail.open()  # once; then kept open for the rest of the pass
                            if mail.send_messages([email_message(user, items)]) == 1:
                                emailed += 1
                                reached += 1
                        except smtplib.SMTPAuthenticationError:
                            logger.warning("reminder emails: Gmail refused the app password")
                            _hang_up(mail)
                            mail = None  # the rest would fail the same way
                            failed += 1
                        except (smtplib.SMTPException, OSError) as error:
                            logger.warning("reminder email failed: %s", type(error).__name__)
                            _hang_up(mail)  # the next one signs in again
                            failed += 1
                    if reached:
                        reminded += 1
                        state.last_sent_at = now
                        state.last_keys = [t.key for t in items]
                        state.save(update_fields=["last_sent_at", "last_keys", "updated_at"])
                    else:  # nothing went out: the next pass may try again
                        Reminders.objects.filter(pk=state.pk, last_sent_at=now).update(
                            last_sent_at=previous
                        )
                except Exception:  # one account's trouble isn't everyone's
                    logger.exception("reminder failed user_id=%s", user.pk)
                    database.close_if_unusable_or_obsolete()
                    failed += 1
    finally:
        if mail is not None:
            _hang_up(mail)
    return Pass(reminded, pushed, emailed, failed, more=False)


def summary(result: Pass) -> dict[str, Any]:
    return {
        "reminded": result.reminded,
        "pushed": result.pushed,
        "emailed": result.emailed,
        "failed": result.failed,
        "more": result.more,
    }
