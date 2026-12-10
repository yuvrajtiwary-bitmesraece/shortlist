# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The last of Hunter (delta 2026-12-08). Addresses it found are kept, as the closest
kind Shortlist still has: a person's address becomes "likely" (it can bounce, and the
card asks whether it did), an HR one from its domain search an "inbox" on the Email HR
card. Hunter's "doesn't exist" check goes with the verification column, so an address
it said doesn't exist is deleted, with the email written to it, unless the user already
marked it sent."""

from django.db import migrations, models


def fold(apps, schema_editor):
    contacts = apps.get_model("emails", "EmailContact").objects
    dead = contacts.filter(verification="invalid", sent_at__isnull=True)
    ids = [str(i) for i in dead.values_list("id", flat=True)]
    if ids:
        apps.get_model("outreach", "OutreachDraft").objects.filter(
            kind="cold_email", meta__email_contact_id__in=ids
        ).delete()
        dead.delete()
    contacts.filter(source="hunter_finder").update(source="likely")
    contacts.filter(source="hunter_domain").update(source="inbox")


class Migration(migrations.Migration):

    dependencies = [
        ('emails', '0008_test_sends'),
        ('outreach', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(fold, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='emailcontact',
            name='verification',
        ),
        migrations.AlterField(
            model_name='emailcontact',
            name='source',
            field=models.CharField(choices=[('public', 'Public'), ('likely', 'Likely'), ('guess', 'Guess'), ('inbox', 'Inbox')], max_length=20),
        ),
    ]
