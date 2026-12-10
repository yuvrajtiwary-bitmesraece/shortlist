# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("profiles", "0002_profile_entry_links"),
    ]

    operations = [
        migrations.AddField(
            model_name="profileentry",
            name="section",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AlterField(
            model_name="profileentry",
            name="kind",
            field=models.CharField(
                choices=[
                    ("experience", "Experience"),
                    ("project", "Project"),
                    ("education", "Education"),
                    ("other", "Other"),
                ],
                max_length=20,
            ),
        ),
    ]
