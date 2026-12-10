# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Work emails no longer use GitHub (delta 2026-12-08): its policies forbid using its
information for unsolicited email. The 7-day cache of what public sources said is
emptied, since some of it came from commits, and the GitHub org column goes."""

from django.db import migrations


def forget(apps, schema_editor):
    apps.get_model("emails", "CompanyMail").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("emails", "0003_public_emails")]

    operations = [
        migrations.RunPython(forget, migrations.RunPython.noop),
        migrations.RemoveField(model_name="companymail", name="org"),
    ]
