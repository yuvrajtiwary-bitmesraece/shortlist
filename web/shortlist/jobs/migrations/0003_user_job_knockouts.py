# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0002_remove_pdl_company_page")]

    operations = [
        migrations.AddField(
            model_name="userjob",
            name="knockouts",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="userjob",
            name="knockouts_for",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
