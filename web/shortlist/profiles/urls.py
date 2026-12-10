# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.urls import path

from . import views

urlpatterns = [
    path("", views.onboarding, name="onboarding"),
    path("resume", views.resume, name="onboarding_resume"),
    path("confirm/<uuid:upload_id>", views.confirm, name="onboarding_confirm"),
    path("done", views.done, name="onboarding_done"),
    path("done/index", views.index_evidence, name="onboarding_index"),
    path("done/github", views.github_import, name="onboarding_github"),
]
