"""Admin allowlist: staff status follows ADMIN_EMAILS on every sign-in."""

from typing import Any

from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from .models import User


def is_admin_email(email: str) -> bool:
    return email.strip().lower() in settings.ADMIN_EMAILS


@receiver(user_logged_in)
def sync_admin_flags(sender: Any, request: HttpRequest, user: User, **kwargs: Any) -> None:
    """Promote allowlisted emails to staff; demote anyone removed from the list."""
    is_admin = is_admin_email(user.email)
    if user.is_staff != is_admin or user.is_superuser != is_admin:
        user.is_staff = is_admin
        user.is_superuser = is_admin
        user.save(update_fields=["is_staff", "is_superuser"])
