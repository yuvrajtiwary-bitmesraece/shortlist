# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.apps import AppConfig


class TasksConfig(AppConfig):
    name = "shortlist.tasks"
    label = "background"  # "tasks" reads like Django's own django.tasks
