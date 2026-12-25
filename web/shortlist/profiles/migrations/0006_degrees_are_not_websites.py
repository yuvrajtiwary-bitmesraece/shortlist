# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Portfolio links that were a degree: "B.Tech" at the top of a resume was read as the
website https://B.Tech (fixed 2026-12-25), and printed as one on tailored resumes."""

import re

from django.db import migrations

DEGREE = re.compile(r"https?://(?:[a-z]\.)*(?:[bm]\.(?:tech|com)|(?:asp|ado|vb)\.net)/?", re.I)


def forget(apps, schema_editor):
    Profile = apps.get_model("profiles", "Profile")
    for profile in Profile.objects.filter(links__has_key="portfolio").only("links"):
        if DEGREE.fullmatch(str(profile.links.get("portfolio") or "")):
            del profile.links["portfolio"]
            profile.save(update_fields=["links"])


class Migration(migrations.Migration):
    dependencies = [("profiles", "0005_remove_pdl_college")]

    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
