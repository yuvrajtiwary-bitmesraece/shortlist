# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from django.urls import path

from . import views

urlpatterns = [
    path("", views.inbox, name="jobs"),
    path("new", views.new, name="jobs_new"),
    path("<uuid:job_id>", views.detail, name="job_detail"),
    path("<uuid:job_id>/details", views.details, name="job_details"),
    path("<uuid:job_id>/fit", views.fit, name="job_fit"),
    path("<uuid:job_id>/delete", views.delete, name="job_delete"),
]
