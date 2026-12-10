# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""People search with Exa on Shortlist's key: which provider ran a search, what it
cost, and a profile link for people whose public profile isn't on LinkedIn."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("referrers", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="referrersearch",
            name="provider",
            field=models.CharField(default="pdl", max_length=20),
        ),
        migrations.AddField(
            model_name="referrersearch",
            name="cost_usd_micros",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="referrercandidate",
            name="profile_url",
            field=models.URLField(blank=True, max_length=500),
        ),
    ]
