# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Error counts for People Data Labs and Hunter, which Shortlist no longer uses
(delta 2026-12-08). Counts only; Exa's stay."""

from django.db import migrations


def forget(apps, schema_editor):
    apps.get_model("ops", "ProviderErrorDay").objects.filter(provider__in=("pdl", "hunter")).delete()


class Migration(migrations.Migration):
    dependencies = [("ops", "0001_initial")]

    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
