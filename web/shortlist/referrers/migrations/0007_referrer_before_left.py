# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# "Undo" on "Left the company" goes back to the request that was sent or accepted.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("referrers", "0006_referrer_search_outlives_user")]

    operations = [
        migrations.AddField(
            model_name="referrercandidate",
            name="before_left",
            field=models.CharField(
                blank=True,
                choices=[
                    ("shown", "Shown"),
                    ("left", "Left"),
                    ("request_sent", "Request Sent"),
                    ("accepted", "Accepted"),
                    ("messaged", "Messaged"),
                    ("referred", "Referred"),
                    ("declined", "Declined"),
                ],
                db_default="",
                default="",
                max_length=20,
            ),
        ),
    ]
