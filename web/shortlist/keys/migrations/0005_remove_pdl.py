# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""People Data Labs is no longer used (delta 2026-12-08): PDL keys saved on Shortlist are
deleted, like Hunter's in 0002 (run again here, in case one was saved since), and so are
the PDL credit counts in provider_usage, which nothing else used. The keys still work at
PDL and Hunter; only Shortlist's encrypted copies go."""

from django.db import migrations, models


def forget(apps, schema_editor):
    apps.get_model("keys", "ApiCredential").objects.filter(provider__in=("pdl", "hunter")).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('keys', '0004_remove_reoon'),
    ]

    operations = [
        migrations.RunPython(forget, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name='providerusage',
            name='provider_usage_unique',
        ),
        migrations.AlterField(
            model_name='apicredential',
            name='provider',
            field=models.CharField(choices=[('gemini', 'Gemini'), ('exa', 'Exa')], max_length=20),
        ),
        migrations.DeleteModel(
            name='ProviderUsage',
        ),
    ]
