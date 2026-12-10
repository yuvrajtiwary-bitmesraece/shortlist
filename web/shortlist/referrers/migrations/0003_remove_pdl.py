# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""People Data Labs is no longer used (delta 2026-12-08): its credit count and
"last verified" date go, and new searches are Exa's. People PDL found stay, and go with
the usual clean-up like anyone else."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('referrers', '0002_exa_people_search'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='referrercandidate',
            name='job_last_verified',
        ),
        migrations.RemoveField(
            model_name='referrersearch',
            name='credits_used',
        ),
        migrations.AlterField(
            model_name='referrercandidate',
            name='provider',
            field=models.CharField(default='exa', max_length=20),
        ),
        migrations.AlterField(
            model_name='referrersearch',
            name='provider',
            field=models.CharField(default='exa', max_length=20),
        ),
    ]
