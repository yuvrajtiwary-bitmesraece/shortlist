# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Person addresses the finder gave out while it still read GitHub commits (2026-12-08,
06:32 to 07:06 UTC) may have come from GitHub, whose policies forbid using its
information for unsolicited email. They're deleted, with the unsent emails written to
them, unless the user already marked one sent. Inboxes (careers@, hello@) never came
from GitHub and stay. "Find their work emails" gives the people new ones, from the
company's site and the web only (the cache was emptied by 0004)."""

from datetime import UTC, datetime

from django.db import migrations

GITHUB_DROPPED = datetime(2026, 12, 8, 7, 10, tzinfo=UTC)  # PR #35 was live by then


def forget(apps, schema_editor):
    contacts = apps.get_model("emails", "EmailContact").objects.filter(
        source__in=("public", "likely"), sent_at__isnull=True, created_at__lt=GITHUB_DROPPED
    )
    ids = [str(i) for i in contacts.values_list("id", flat=True)]
    apps.get_model("outreach", "OutreachDraft").objects.filter(
        kind="cold_email", meta__email_contact_id__in=ids
    ).delete()
    contacts.delete()


class Migration(migrations.Migration):
    dependencies = [("emails", "0004_no_github"), ("outreach", "0001_initial")]

    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
