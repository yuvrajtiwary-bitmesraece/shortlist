# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The CI smoke test's user (docker.yml, spec 9): run inside the web container.

    docker compose exec -T web python scripts/smoke_seed.py

Makes a made-up user as onboarding would leave them, using the same services and the AI
service in fake mode: the profile comes from /v1/profile/extract (the fake reply's
fictional person) and is saved with save_confirmed, the evidence is embedded through
/v1/embed, and one pasted job is added. Prints JSON with a session cookie for that user,
so the smoke test can then act as them over HTTP. Refuses to run with real LLM calls.
"""

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.container")
django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY  # noqa: E402
from django.contrib.sessions.backends.db import SessionStore  # noqa: E402
from django.utils import timezone  # noqa: E402

from shortlist.accounts.models import User  # noqa: E402
from shortlist.jobs import services as jobs  # noqa: E402
from shortlist.profiles import services as profiles  # noqa: E402
from shortlist.profiles.models import ResumeUpload  # noqa: E402
from shortlist.runs import ai_client  # noqa: E402

EMAIL = "smoke@shortlist.invalid"
RESUME_TEXT = "A made-up resume for the smoke test. Fake mode answers with its own person."
JOB_TEXT = """Backend Engineer (Python) at Northwind Labs, Bengaluru (hybrid).

What you'll need:
- Building REST APIs in Python with Django or Flask
- PostgreSQL, including query tuning
- Automated tests and CI

Nice to have: Docker, Kafka.
"""


def main() -> None:
    extraction = ai_client.extract_profile(RESUME_TEXT)
    data = extraction.get("profile") or {}
    if not data.get("experiences"):
        sys.exit("The AI service didn't return a profile. Is LLM_MODE=fake?")

    user = User.objects.filter(email=EMAIL).first() or User.objects.create_user(EMAIL)
    profiles.get_profile(user)  # sign-in makes it; save_confirmed expects it
    upload, _ = ResumeUpload.objects.update_or_create(
        user=user,
        sha256="0" * 64,
        defaults={"page_count": 1, "extraction": extraction, "url_map": {},
                  "extracted_at": timezone.now()},
    )  # fmt: skip
    profile_data = {
        "full_name": "Sam Tester",
        "contact_email": "sam.tester@example.com",
        "phone": "",
        "city": "Bengaluru",
        "linkedin": "",
        "github_username": "",
        "portfolio": "",
        "skills": data.get("skills") or [],
        "years_experience": Decimal("0.5"),
        "grad_year": 2026,
        "skill_lines": data.get("skill_lines") or [],
        "achievements": data.get("achievements") or [],
    }
    education = [
        {k: e.get(k) or "" for k in ("school", "degree", "field", "start", "end", "score")}
        for e in data.get("education") or []
    ]
    experience = [
        {**{k: e.get(k) or "" for k in ("org", "title", "location", "start", "end")},
         "bullets": e.get("bullets") or []}
        for e in data["experiences"]
    ]  # fmt: skip
    projects = [
        {"name": p.get("name") or "", "tech": p.get("tech") or [], "links": [],
         "bullets": p.get("bullets") or []}
        for p in data.get("projects") or []
    ]  # fmt: skip
    profiles.save_confirmed(user, upload, profile_data, education, experience, projects)
    embedded = profiles.embed_pending(user)
    if not embedded:
        sys.exit("Nothing was embedded: the AI service's /v1/embed didn't answer.")

    user_job = jobs.add_job(user, text=JOB_TEXT)

    session = SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session.create()

    print(
        json.dumps(
            {
                "session_cookie": settings.SESSION_COOKIE_NAME,
                "session": session.session_key,
                "job_id": str(user_job.job_id),
                "embedded": embedded,
            }
        )
    )


if __name__ == "__main__":
    main()
