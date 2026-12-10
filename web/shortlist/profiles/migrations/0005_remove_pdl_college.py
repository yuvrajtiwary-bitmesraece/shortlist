# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The college's PDL name and LinkedIn page, which only People Data Labs filled in
(delta 2026-12-08: PDL is no longer used)."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('profiles', '0004_longer_resume_lines'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='profile',
            name='college_canonical',
        ),
        migrations.RemoveField(
            model_name='profile',
            name='college_linkedin_url',
        ),
    ]
