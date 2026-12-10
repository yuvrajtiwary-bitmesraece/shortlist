# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.db import migrations

from shortlist.common.supabase import REVOKE_API_ROLES_SQL


class Migration(migrations.Migration):
    """Spec 7: revoke Supabase's API roles from every app table (see common/supabase.py).

    Depends on the apps that existed when it was written; tables created later are
    covered by the default privileges it changes."""

    dependencies = [
        ("common", "0001_initial"),
        ("accounts", "0001_initial"),
        ("profiles", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(REVOKE_API_ROLES_SQL, reverse_sql=migrations.RunSQL.noop),
    ]
