# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A resume line is kept whole: 1000 characters for names, titles and schools.
Widening a varchar is a catalogue change in Postgres; no table rewrite."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("profiles", "0003_profile_entry_other"),
    ]

    operations = [
        migrations.AlterField(
            model_name="profile",
            name="college_name",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profile",
            name="degree",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profile",
            name="field",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profileentry",
            name="org",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profileentry",
            name="title",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profileentry",
            name="field",
            field=models.CharField(blank=True, max_length=1000),
        ),
        migrations.AlterField(
            model_name="profileentry",
            name="location",
            field=models.CharField(blank=True, max_length=1000),
        ),
    ]
