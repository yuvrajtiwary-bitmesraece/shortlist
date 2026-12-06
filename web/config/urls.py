from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path

from shortlist.common.views import home
from shortlist.ops.views import healthz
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
    path("runs/<uuid:run_id>/events", run_events, name="run_events"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
