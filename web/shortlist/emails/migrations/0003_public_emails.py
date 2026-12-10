# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Work emails from public sources instead of Hunter (delta 2026-12-08).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('emails', '0002_emailcontact_sent_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='emailcontact',
            name='basis',
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name='emailcontact',
            name='found_at',
            field=models.URLField(blank=True, max_length=500),
        ),
        migrations.AlterField(
            model_name='emailcontact',
            name='source',
            field=models.CharField(choices=[('public', 'Public'), ('likely', 'Likely'), ('inbox', 'Inbox'), ('hunter_finder', 'Finder'), ('hunter_domain', 'Domain')], max_length=20),
        ),
        migrations.CreateModel(
            name='CompanyMail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('domain', models.CharField(max_length=200, unique=True)),
                ('company_key', models.CharField(db_index=True, max_length=200)),
                ('mx', models.BooleanField(null=True)),
                ('org', models.CharField(blank=True, max_length=100)),
                ('seen', models.JSONField(blank=True, default=list)),
                ('counts', models.JSONField(blank=True, default=dict)),
                ('checked_at', models.DateTimeField()),
            ],
            options={
                'db_table': 'company_mail',
            },
        ),
    ]
