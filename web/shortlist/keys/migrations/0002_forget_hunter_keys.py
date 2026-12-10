# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Hunter keys saved before Shortlist stopped using Hunter (delta 2026-12-08) are deleted:
nothing uses them now, and with Hunter's key page gone nobody could delete them from
the site. The key itself still works at Hunter; only Shortlist's encrypted copy goes."""

from django.db import migrations


def forget(apps, schema_editor):
    apps.get_model("keys", "ApiCredential").objects.filter(provider="hunter").delete()


class Migration(migrations.Migration):
    dependencies = [("keys", "0001_initial")]

    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
