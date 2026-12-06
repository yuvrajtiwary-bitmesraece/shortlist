from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path

from shortlist.common.views import home
from shortlist.emails import views as emails
from shortlist.keys import views as keys
from shortlist.ops.views import healthz
from shortlist.outreach import views as outreach
from shortlist.referrers import views as referrers
from shortlist.resumes import views as resumes
from shortlist.runs.views import ai_token, run_events

# The admin has no password form: it sends people to Google sign-in, and only
# staff (emails in ADMIN_EMAILS) get in.
admin.site.login = secure_admin_login(admin.site.login)  # type: ignore[method-assign]
admin.site.site_header = "Shortlist admin"
admin.site.site_title = "Shortlist admin"

urlpatterns = [
    path("", home, name="home"),
    path("healthz", healthz, name="healthz"),
    path("ai/token", ai_token, name="ai_token"),
    path("onboarding/", include("shortlist.profiles.urls")),
    path("jobs/", include("shortlist.jobs.urls")),
    path("jobs/<uuid:job_id>/resume", resumes.card, name="job_resume"),
    path("jobs/<uuid:job_id>/messages", outreach.messages_card, name="job_messages"),
    path("jobs/<uuid:job_id>/answers", outreach.answers, name="job_answers"),
    path("jobs/<uuid:job_id>/referrers", referrers.card, name="job_referrers"),
    path("jobs/<uuid:job_id>/referrers/find", referrers.find, name="referrers_find"),
    path("jobs/<uuid:job_id>/referrers/notes", referrers.write_notes, name="referrers_notes"),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/status",
        referrers.status,
        name="referrer_status",
    ),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/replace",
        referrers.replace,
        name="referrer_replace",
    ),
    path(
        "jobs/<uuid:job_id>/referrers/<uuid:candidate_id>/email",
        emails.find_email,
        name="referrer_find_email",
    ),
    path("jobs/<uuid:job_id>/emails", emails.hr_card, name="emails_card"),
    path("jobs/<uuid:job_id>/emails/hr", emails.find_hr, name="emails_find_hr"),
    path("jobs/<uuid:job_id>/emails/drafts", emails.write_drafts, name="emails_drafts"),
    path(
        "jobs/<uuid:job_id>/emails/<uuid:contact_id>/verify",
        emails.verify,
        name="email_verify",
    ),
    path("settings", outreach.settings_page, name="settings"),
    path("keys/<slug:provider>", keys.key_page, name="key_page"),
    path("runs/<uuid:run_id>/events", run_events, name="run_events"),
    path("runs/<uuid:run_id>/review", resumes.review, name="run_review"),
    path("resumes/<uuid:version_id>/pdf", resumes.download, name="resume_pdf"),
    path("resumes/<uuid:version_id>/revoke", resumes.revoke, name="resume_revoke"),
    path("r/<str:token>", resumes.shared, name="shared_resume"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
