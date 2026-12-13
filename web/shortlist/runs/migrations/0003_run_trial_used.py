# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("runs", "0002_llm_usage_daily")]

    operations = [
        migrations.AddField(
            model_name="run",
            name="trial_used",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
