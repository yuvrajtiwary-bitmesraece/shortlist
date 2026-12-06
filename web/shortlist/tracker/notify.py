"""Notifications (spec 3.11): the in-app list for now. EarlyBird's Telegram bot joins as
a second channel in Block 10. Each notification links back into Shortlist."""

from typing import Any

from django.utils import timezone

from shortlist.accounts.models import User

from .models import Notification

MAX_TEXT = 500


def send(user_id: Any, kind: str, text: str, url: str) -> Notification:
    return Notification.objects.create(
        user_id=user_id,
        kind=kind,
        text=text[:MAX_TEXT],
        url=url[:300],
        delivered_at=timezone.now(),
    )


def admins(kind: str, text: str, url: str) -> int:
    """The same notification to every staff account (ADMIN_EMAILS)."""
    staff = list(User.objects.filter(is_staff=True, is_active=True).values_list("pk", flat=True))
    now = timezone.now()
    Notification.objects.bulk_create(
        Notification(user_id=pk, kind=kind, text=text[:MAX_TEXT], url=url, delivered_at=now)
        for pk in staff
    )
    return len(staff)


def unread_count(user: Any) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def mark_read(user: Any) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).update(
        read_at=timezone.now()
    )
