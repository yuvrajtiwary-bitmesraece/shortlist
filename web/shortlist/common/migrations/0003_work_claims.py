# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("common", "0002_revoke_supabase_api_roles")]

    operations = [
        migrations.CreateModel(
            name="WorkClaim",
            fields=[
                ("key", models.BigIntegerField(primary_key=True, serialize=False)),
                ("until", models.DateTimeField()),
            ],
            options={"db_table": "work_claims"},
        ),
    ]
