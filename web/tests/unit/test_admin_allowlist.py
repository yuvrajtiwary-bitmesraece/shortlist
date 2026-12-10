# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.test import override_settings

from shortlist.accounts.signals import is_admin_email


@override_settings(ADMIN_EMAILS=frozenset({"owner@example.com"}))
def test_admin_email_match_ignores_case_and_spaces() -> None:
    assert is_admin_email("owner@example.com")
    assert is_admin_email("  Owner@Example.COM ")
    assert not is_admin_email("someone@example.com")
    assert not is_admin_email("")
