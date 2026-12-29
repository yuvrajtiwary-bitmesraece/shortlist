# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Applications still waiting get back the channels their history shows (2026-12-29).

"I applied" pressed in the same visit as "I sent it" or "Request sent" saved "Applied on
their site" alone: the ticks beside it were only drawn with the page. Follow-ups go by the
channel, so the people already written to got none. An event that brings its channel back
says so (added_channel), so "Undo" takes the channel away again, as for one marked later.
"""

from typing import Any

from django.db import migrations

ORDER = ("cold_apply", "referral", "email")
MARKED = ("referral_requested", "email_sent")


def restore(apps: Any, _schema_editor: Any) -> None:
    application_model = apps.get_model("tracker", "Application")
    event_model = apps.get_model("tracker", "ApplicationEvent")
    waiting = application_model.objects.filter(status="applied").exclude(next_action="")
    for application in waiting.iterator():
        found = event_model.objects.filter(application=application, type__in=MARKED)
        lost = [e for e in found if e.channel in ORDER and e.channel not in application.channels]
        if not lost:
            continue
        channels = {*application.channels, *(e.channel for e in lost)}
        application.channels = [c for c in ORDER if c in channels]
        application.save(update_fields=["channels"])
        for event in lost:
            event.data = {**(event.data or {}), "added_channel": True}
            event.save(update_fields=["data"])


class Migration(migrations.Migration):
    dependencies = [("tracker", "0002_reminders")]

    operations = [migrations.RunPython(restore, migrations.RunPython.noop)]
