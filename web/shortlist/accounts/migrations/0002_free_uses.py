# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# A deleted account's free use, kept under a keyed hash of its email (delta 2026-12-09).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="FreeUse",
            fields=[
                (
                    "email_hash",
                    models.CharField(max_length=64, primary_key=True, serialize=False),
                ),
                ("trial_runs_left", models.SmallIntegerField()),
                ("counters", models.JSONField(blank=True, default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "free_uses",
            },
        ),
    ]
