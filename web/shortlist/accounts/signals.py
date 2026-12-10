# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Admin allowlist: staff status follows ADMIN_EMAILS on every sign-in, for an email
the sign-in provider verified (Google says so in its `email_verified` claim, which allauth
keeps on the EmailAddress row). Security audit, 2026-12-09: the allowlist trusted the
address alone.

Also: a new account for an email that was deleted before carries on with its free use
(accounts/free_uses.py, delta 2026-12-09)."""

from typing import Any

from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.http import HttpRequest

from . import free_uses
from .models import User


def is_admin_email(email: str) -> bool:
    return email.strip().lower() in settings.ADMIN_EMAILS


def email_verified(user: User) -> bool:
    from allauth.account.models import EmailAddress

    return EmailAddress.objects.filter(user=user, email__iexact=user.email, verified=True).exists()


@receiver(user_logged_in)
def sync_admin_flags(sender: Any, request: HttpRequest, user: User, **kwargs: Any) -> None:
    """Promote allowlisted emails to staff; demote anyone removed from the list."""
    is_admin = is_admin_email(user.email) and email_verified(user)
    if user.is_staff != is_admin or user.is_superuser != is_admin:
        user.is_staff = is_admin
        user.is_superuser = is_admin
        user.save(update_fields=["is_staff", "is_superuser"])


@receiver(post_save, sender=User)
def carry_free_use(
    sender: Any, instance: User, created: bool, raw: bool = False, **kwargs: Any
) -> None:
    """An email whose account was deleted gets its free use back, not a fresh one
    (accounts/free_uses.py)."""
    if created and not raw:
        free_uses.claim(instance)
