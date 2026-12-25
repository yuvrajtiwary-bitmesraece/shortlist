# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path

from shortlist.accounts.views import demo_start
from shortlist.common.views import home, landing_actions
from shortlist.emails import views as emails
from shortlist.integrations.earlybird import views as earlybird
from shortlist.keys import views as keys
from shortlist.ops.views import healthz, speculation_rules, status_page
from shortlist.outreach import views as outreach
from shortlist.privacy import views as privacy
from shortlist.referrers import views as referrers
from shortlist.resumes import views as resumes
from shortlist.runs.views import ai_token, run_events
from shortlist.tasks import views as internal
from shortlist.tracker import reminder_views as reminders
from shortlist.tracker import views as tracker

# The admin has no password form: it sends people to Google sign-in, and only
# staff (emails in ADMIN_EMAILS) get in.
admin.site.login = secure_admin_login(admin.site.login)  # type: ignore[method-assign]
admin.site.site_header = "Shortlist admin"
admin.site.site_title = "Shortlist admin"

urlpatterns = [
    path("", home, name="home"),
    path("landing/actions", landing_actions, name="landing_actions"),
    path("healthz", healthz, name="healthz"),
    path("speculation-rules.json", speculation_rules, name="speculation_rules"),
    path("status", status_page, name="status"),
    path("demo", demo_start, name="demo"),
    path("ai/token", ai_token, name="ai_token"),
    path("onboarding/", include("shortlist.profiles.urls")),
    path("jobs/", include("shortlist.jobs.urls")),
    path("jobs/<uuid:job_id>/resume", resumes.card, name="job_resume"),
    path("jobs/<uuid:job_id>/ready", resumes.ready, name="job_ready"),
    path("jobs/<uuid:job_id>/messages", outreach.messages_card, name="job_messages"),
    path("jobs/<uuid:job_id>/answers", outreach.answers, name="job_answers"),
    path("jobs/<uuid:job_id>/email-sent", outreach.mark_email_sent, name="job_email_sent"),
    path("jobs/<uuid:job_id>/track", tracker.job_card, name="job_tracker"),
    path("jobs/<uuid:job_id>/applied", tracker.apply, name="job_applied"),
    path("jobs/<uuid:job_id>/referrers", referrers.card, name="job_referrers"),
    path("jobs/<uuid:job_id>/referrers/find", referrers.find, name="referrers_find"),
    path("jobs/<uuid:job_id>/referrers/notes", referrers.write_notes, name="referrers_notes"),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/status",
        referrers.status,
        name="referrer_status",
    ),
    path(
        "jobs/<uuid:job_id>/referrers/emails",
        emails.find_for_people,
        name="referrers_emails",
    ),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/email-search",
        emails.find_for_person,
        name="referrer_email_search",
    ),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/email-guess",
        emails.guess_for_person,
        name="referrer_email_guess",
    ),
    path("jobs/<uuid:job_id>/emails", emails.hr_card, name="emails_card"),
    path("jobs/<uuid:job_id>/emails/hr", emails.find_hr, name="emails_find_hr"),
    path("jobs/<uuid:job_id>/emails/drafts", emails.write_drafts, name="emails_drafts"),
    path(
        "jobs/<uuid:job_id>/emails/<uuid:contact_id>/sent",
        emails.mark_sent,
        name="email_sent",
    ),
    path(
        "jobs/<uuid:job_id>/emails/<uuid:contact_id>/outcome",
        emails.mark_outcome,
        name="email_outcome",
    ),
    path("applications", tracker.applications, name="applications"),
    path("applications/<uuid:application_id>", tracker.application, name="application"),
    path("applications/<uuid:application_id>/update", tracker.update, name="application_update"),
    path(
        "applications/<uuid:application_id>/status", tracker.set_status, name="application_status"
    ),
    path("applications/<uuid:application_id>/check", tracker.check, name="application_check"),
    path(
        "applications/<uuid:application_id>/followups/<uuid:draft_id>/sent",
        tracker.followup_sent,
        name="followup_sent",
    ),
    path("notifications", tracker.notifications, name="notifications"),
    path("stats", tracker.stats_page, name="stats"),
    path("internal/tasks/run", internal.run_task, name="internal_task_run"),
    path("internal/schedules/<slug:name>", internal.run_schedule, name="internal_schedule"),
    path("internal/cron/<slug:name>", internal.run_cron, name="internal_cron"),
    path("internal/earlybird/link", earlybird.link, name="earlybird_link"),
    path(
        "internal/earlybird/prepared/<uuid:run_id>",
        earlybird.prepared,
        name="earlybird_prepared",
    ),
    path("eb/<uuid:posting_id>", earlybird.open_posting, name="earlybird_posting"),
    path("settings", outreach.settings_page, name="settings"),
    path("reminders/email", reminders.email_row, name="reminders_email"),
    path("reminders/push", reminders.push_subscribe, name="push_subscribe"),
    path("reminders/push/remove", reminders.push_remove, name="push_remove"),
    path("reminders/push/test", reminders.push_test, name="push_test"),
    path("reminders/stop/<str:token>", reminders.stop, name="reminders_stop"),
    path("sw.js", reminders.service_worker, name="service_worker"),
    path("settings/earlybird", earlybird.card, name="earlybird_card"),
    path("privacy", privacy.privacy_page, name="privacy"),
    path("privacy/export", privacy.export, name="privacy_export"),
    path("privacy/delete", privacy.delete, name="privacy_delete"),
    path("keys/<slug:provider>", keys.key_page, name="key_page"),
    path("runs/<uuid:run_id>/events", run_events, name="run_events"),
    path("runs/<uuid:run_id>/review", resumes.review, name="run_review"),
    path("resumes/<uuid:version_id>/pdf", resumes.download, name="resume_pdf"),
    path("resumes/<uuid:version_id>/revoke", resumes.revoke, name="resume_revoke"),
    path("r/<str:token>", resumes.shared, name="shared_resume"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
