"""The company's LinkedIn page, which only People Data Labs filled in (delta 2026-12-08:
PDL is no longer used)."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('jobs', '0001_initial'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='job',
            name='company_linkedin_url',
        ),
    ]
