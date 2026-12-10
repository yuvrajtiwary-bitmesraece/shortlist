# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.apps import AppConfig


class EarlyBirdConfig(AppConfig):
    name = "shortlist.integrations.earlybird"
    label = "earlybird"
    verbose_name = "EarlyBird"
