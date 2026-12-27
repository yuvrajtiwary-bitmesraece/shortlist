# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The demo (spec 3.2, 11): "Try the demo" signs a visitor in as one shared, read-only
sample account. No Google sign-in, no keys, no API calls.

- The account is made up: Asha Verma, a backend engineer in Pune, with Microsoft's
  fictional company names. Nothing in it belongs to a real person.
- `ensure()` creates it on the first visit and builds it again after a week, so its
  dates ("applied 8 days ago") stay believable. `refresh()` does that at night, a day
  earlier: building it takes a moment, and signs out anyone looking at the old one.
- `DemoMiddleware` (middleware.py) refuses every write for this account and runs each of
  its requests in a transaction that is rolled back, so even a page that marks
  notifications read changes nothing. While a demo request runs, `guard()` makes every
  client of an outside service (the AI service, Exa, GitHub, DNS, Gemini, Storage,
  QStash, EarlyBird, job links and company sites) refuse before it sends anything.
"""

import hashlib
import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction

from shortlist.accounts.models import User
from shortlist.common.outside import DemoBlocked as DemoBlocked

DEMO_EMAIL = "demo@shortlist.invalid"
REBUILD_AFTER = timedelta(days=7)
REFRESH_AFTER = timedelta(days=6)  # by the nightly clean-up, before a visitor has to wait
MESSAGE = (
    "This is the read-only demo, so nothing here can be changed or sent. "
    "Sign in with Google to use Shortlist with your own resume."
)


def is_demo(user: Any) -> bool:
    return bool(getattr(user, "is_authenticated", False)) and user.email == DEMO_EMAIL


def enabled() -> bool:
    return bool(settings.DEMO_ENABLED)


def refresh(now: datetime) -> int:
    """At night: 1 if the demo account was old enough to build again. One nobody has
    opened yet is left to the first visit."""
    user = User.objects.filter(email=DEMO_EMAIL).first()
    if not enabled() or user is None or now - user.date_joined < REFRESH_AFTER:
        return 0
    ensure(now, REFRESH_AFTER)
    return 1


def ensure(now: datetime, after: timedelta = REBUILD_AFTER) -> User:
    """The demo account, built if it's missing or older than a week."""
    user = User.objects.filter(email=DEMO_EMAIL).first()
    if user is not None and now - user.date_joined < after:
        return user
    try:
        with transaction.atomic():
            if user is not None:
                user.delete()
            return build(now)
    except IntegrityError:
        # Another first visit built it at the same moment. Anything else is a real error.
        built = User.objects.filter(email=DEMO_EMAIL).first()
        if built is None:
            raise
        return built


# --- The sample data ----------------------------------------------------------------

EXPERIENCE = [
    {
        "org": "Northwind Traders",
        "title": "Software Engineer",
        "location": "Pune",
        "start": "Jul 2024",
        "end": "Present",
        "bullets": [
            "Built a Django REST API for warehouse stock updates, serving 3 internal apps",
            "Cut the p95 latency of the order search endpoint from 1.2 s to 300 ms with "
            "PostgreSQL indexes and query rewrites",
            "Wrote pytest suites for the billing service, raising its coverage from 41% to 78%",
            "Moved nightly CSV imports to Celery tasks with retries, ending manual re-runs",
        ],
    },
    {
        "org": "Contoso Retail",
        "title": "Backend Intern",
        "location": "Pune",
        "start": "Jan 2024",
        "end": "Jun 2024",
        "bullets": [
            "Added JWT authentication to a Flask service used by the store app",
            "Containerised two services with Docker for the team's local setup",
        ],
    },
]
PROJECTS = [
    {
        "title": "Queue Monitor",
        "url": "https://example.com/queue-monitor",
        "bullets": [
            "Built a dashboard that shows Redis queue depth and failed jobs, with alerts "
            "when a queue backs up",
        ],
    },
]
EDUCATION = {
    "org": "Fabrikam Institute of Technology",
    "title": "B.Tech",
    "field": "Computer Science",
    "location": "Pune",
    "start": "2020",
    "end": "2024",
    "score": "8.4 CGPA",
}
SKILLS = ["Python", "Django", "Flask", "PostgreSQL", "pytest", "Docker", "Celery", "Git"]

JOBS: list[dict[str, Any]] = [
    {
        "key": "woodgrove",
        "title": "Backend Engineer (Python)",
        "company": "Woodgrove Bank",
        "location": "Bengaluru, India (hybrid)",
        "days_ago": 16,
        "score": 88,
        "recommendation": "apply",
        "summary": "Strong on Django, PostgreSQL and testing. Kafka is the one gap.",
        "musts": [
            ("Building REST APIs in Python with Django or Flask", ["Python", "Django"], 0),
            ("PostgreSQL, including query tuning", ["PostgreSQL"], 1),
            ("Automated tests and CI", ["pytest", "CI"], 2),
        ],
        "nices": [
            ("Docker", ["Docker"], 5),
            ("Message queues such as Kafka", ["Kafka"], None),
        ],
        "application": {
            "days_ago": 12,
            "channels": ["referral", "cold_apply"],
            "status": "interview",
            "events": [
                (12, "applied", "cold_apply"),
                (12, "referral_requested", "referral"),
                (10, "request_accepted", "referral"),
                (5, "reply", ""),
                (3, "interview", ""),
            ],
        },
    },
    {
        "key": "relecloud",
        "title": "Software Engineer, Platform",
        "company": "Relecloud",
        "location": "Pune, India",
        "days_ago": 4,
        "score": 71,
        "recommendation": "stretch",
        "summary": "Good backend base; less proof of infrastructure work.",
        "musts": [
            ("Python services in production", ["Python"], 0),
            ("Docker and container workflows", ["Docker"], 5),
            ("Kubernetes in production", ["Kubernetes"], None),
        ],
        "nices": [("Background jobs and queues", ["Celery"], 3)],
    },
    {
        "key": "tailspin",
        "title": "Senior Backend Engineer",
        "company": "Tailspin Toys",
        "location": "Remote, India",
        "days_ago": 2,
        "score": 40,  # the skills match, but a blocking knockout caps it at 40
        "recommendation": "skip",
        "summary": "The skills match, but it asks for 5+ years and you have 1.5.",
        "knockouts": [
            {
                "type": "years",
                "detail": "Asks for 5+ years of experience; you have 1.5.",
                "severity": "block",
            }
        ],
        "musts": [
            ("5+ years building backend systems", ["Python"], 0),
            ("PostgreSQL at scale", ["PostgreSQL"], 1),
        ],
        "nices": [],
    },
    {
        "key": "proseware",
        "title": "Full-stack Developer",
        "company": "Proseware",
        "location": "Hyderabad, India",
        "days_ago": 0,
    },
]
# Older applications, so the stats page has something to show.
PAST = [
    ("Litware", "Python Developer", 30, ["email"], "replied", [(30, "email_sent"), (24, "reply")]),
    ("Fourth Coffee", "Backend Developer", 28, ["cold_apply"], "no_response", [(28, "applied")]),
    ("Trey Research", "Software Engineer", 21, ["cold_apply"], "rejected",
     [(21, "applied"), (14, "rejected")]),
    # Still waiting: its last follow-up comes on day 14, about when the demo is built again.
    ("Alpine Ski House", "Junior Backend Engineer", 8, ["referral"], "applied",
     [(8, "referral_requested")]),
]  # fmt: skip


def _file_name(name: str, *, company: str, role: str) -> str:
    """Name_Company_Role.pdf, like the AI service's renderer.file_name."""
    parts = (re.sub(r"[^A-Za-z0-9]+", "_", p).strip("_") for p in (name, company, role))
    return "_".join(p for p in parts if p) + ".pdf"


def _sha256(text: str) -> str:
    """Jobs are unique per owner and text (jobs_owner_text_unique), as add_job saves them."""
    return hashlib.sha256(text.encode()).hexdigest()


def _description(job: dict[str, Any]) -> str:
    lines = [f"{job['title']} at {job['company']} ({job['location']}).", "", "What you'll need:"]
    lines += [f"- {text}" for text, _, _ in job.get("musts", [])]
    if job.get("nices"):
        lines += ["", "Nice to have:"] + [f"- {text}" for text, _, _ in job["nices"]]
    lines += ["", "This is a sample job in Shortlist's demo."]
    return "\n".join(lines)


def _parsed(job: dict[str, Any]) -> dict[str, Any]:
    remote = job["location"].startswith("Remote")
    mode = "remote" if remote else "hybrid" if "hybrid" in job["location"] else "onsite"
    return {
        "title": job["title"],
        "company": job["company"],
        "location": job["location"],
        "cities": [] if remote else [job["location"].split(",")[0]],
        "work_mode": mode,
        "employment_type": "full_time",
        "min_years": 5 if job["key"] == "tailspin" else 1,
        "max_years": None,
        "seniority": "senior" if job["key"] == "tailspin" else "junior",
        "role_category": "backend",
        "must_have": [{"text": t, "skills": s} for t, s, _ in job.get("musts", [])],
        "nice_to_have": [{"text": t, "skills": s} for t, s, _ in job.get("nices", [])],
        "education_requirements": {
            "text": "",
            "min_degree": "bachelor",
            "required": False,
            "fields": [],
        },
        "other_requirements": [],
        "application_questions": [f"Why do you want to work at {job['company']}?"],
        "job_id": None,
    }


def build(now: datetime) -> User:
    """Every row of the demo account, dated relative to `now`."""
    from shortlist.jobs.models import Job, UserJob
    from shortlist.outreach.models import OutreachDraft
    from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry
    from shortlist.resumes.models import ResumeVersion
    from shortlist.runs.models import FitReport, Run, RunEvent
    from shortlist.tracker.models import Notification

    user = User.objects.create_user(DEMO_EMAIL, first_name="Asha", last_name="Verma")
    User.objects.filter(pk=user.pk).update(date_joined=now)
    user.date_joined = now
    user.set_unusable_password()
    user.save(update_fields=["password"])
    Profile.objects.filter(user=user).delete()  # a signal may have made an empty one
    Profile.objects.create(
        user=user,
        full_name="Asha Verma",
        contact_email="asha.verma@example.com",
        city="Pune",
        links={"portfolio": "https://example.com/asha"},
        college_name=EDUCATION["org"],
        degree="B.Tech",
        field="Computer Science",
        grad_year=2024,
        years_experience=Decimal("1.5"),
        skills=SKILLS,
        brief_line="Backend engineer: Django, PostgreSQL and tests, 1.5 years in production",
        onboarding_state=Profile.Onboarding.DONE,
        is_demo=True,
    )

    evidence: list[EvidenceItem] = []

    def entry(kind: str, order: int, **fields: Any) -> ProfileEntry:
        return ProfileEntry.objects.create(user=user, kind=kind, sort_order=order, **fields)

    for order, item in enumerate(EXPERIENCE):
        row = entry(
            ProfileEntry.Kind.EXPERIENCE,
            order,
            org=item["org"],
            title=item["title"],
            location=item["location"],
            start_date=item["start"],
            end_date=item["end"],
        )
        for text in item["bullets"]:
            evidence.append(
                EvidenceItem.objects.create(
                    user=user,
                    entry=row,
                    source=EvidenceItem.Source.RESUME_BULLET,
                    source_ref=f"Experience › {item['org']}",
                    text=text,
                )
            )
    for order, item in enumerate(PROJECTS, start=len(EXPERIENCE)):
        row = entry(
            ProfileEntry.Kind.PROJECT,
            order,
            title=item["title"],
            url=item["url"],
            links=[item["url"]] if item["url"] else [],
        )
        for text in item["bullets"]:
            evidence.append(
                EvidenceItem.objects.create(
                    user=user,
                    entry=row,
                    source=EvidenceItem.Source.RESUME_BULLET,
                    source_ref=f"Projects › {item['title']}",
                    text=text,
                )
            )
    entry(
        ProfileEntry.Kind.EDUCATION,
        len(EXPERIENCE) + len(PROJECTS),
        org=EDUCATION["org"],
        title=EDUCATION["title"],
        field=EDUCATION["field"],
        location=EDUCATION["location"],
        start_date=EDUCATION["start"],
        end_date=EDUCATION["end"],
        score=EDUCATION["score"],
    )
    EvidenceItem.objects.create(
        user=user,
        source=EvidenceItem.Source.RESUME_SKILLS,
        source_ref="Skills",
        text="Skills: " + ", ".join(SKILLS),
    )

    for spec in JOBS:
        created = now - timedelta(days=spec["days_ago"], hours=3)
        job = Job.objects.create(
            source=Job.Source.PASTE,
            owner=user,
            title=spec["title"],
            company=spec["company"],
            location_raw=spec["location"],
            description=_description(spec),
            description_sha256=_sha256(_description(spec)),
            parsed=_parsed(spec) if "musts" in spec else None,
            parsed_model="demo" if "musts" in spec else "",
            parsed_at=created if "musts" in spec else None,
        )
        status = UserJob.Status.NEW
        if "score" in spec:
            status = UserJob.Status.APPLIED if "application" in spec else UserJob.Status.PREPARED
        user_job = UserJob.objects.create(
            user=user, job=job, origin=UserJob.Origin.PASTE, status=status
        )
        Job.objects.filter(pk=job.pk).update(created_at=created)
        UserJob.objects.filter(pk=user_job.pk).update(created_at=created)
        if "score" not in spec:
            continue

        run = Run.objects.create(
            user=user,
            job=job,
            billing=Run.Billing.TRIAL,
            status=Run.Status.COMPLETED,
            thread_id="demo",
            llm_calls=9,
            input_tokens=18_400,
            output_tokens=3_100,
            started_at=created + timedelta(minutes=1),
            finished_at=created + timedelta(minutes=4),
        )
        Run.objects.filter(pk=run.pk).update(created_at=created + timedelta(minutes=1))
        rows = [("must", text, skills, index) for text, skills, index in spec["musts"]] + [
            ("nice", text, skills, index) for text, skills, index in spec["nices"]
        ]
        requirements = []
        for n, (kind, text, _skills, index) in enumerate(rows, start=1):
            proven = index is not None
            requirements.append(
                {
                    "id": f"r{n}",
                    "kind": kind,
                    "text": text,
                    "status": "proven" if proven else "missing",
                    "evidence_ids": [str(evidence[index].id)] if proven else [],
                    "note": "" if proven else "Nothing in your evidence shows this yet.",
                }
            )
        FitReport.objects.create(
            run=run,
            score=spec["score"],
            recommendation=spec["recommendation"],
            summary=spec["summary"],
            requirements=requirements,
            knockouts=spec.get("knockouts", []),
        )
        proven_count = sum(1 for r in requirements if r["status"] == "proven")
        timeline = [
            ("step_finished", "load_context",
             f"Your profile has {len(evidence) + 1} evidence items to check against."),
            ("step_finished", "parse_job",
             f"Found {len(spec['musts'])} must-haves and {len(spec['nices'])} nice-to-haves."),
            ("step_finished", "fit_check",
             f"Fit score {spec['score']}/100: {proven_count} of {len(requirements)} "
             "requirements proven."),
            ("step_finished", "draft_resume", "Picked 6 lines for this job; reworded 0."),
            ("step_finished", "verify_claims", "Every line is backed by your evidence."),
            ("progress", "human_review", "You approved your resume."),
            ("step_finished", "render_pdf", "Your one-page PDF is ready."),
            ("completed", "", "Your tailored resume and messages are ready."),
        ]  # fmt: skip
        for seq, (type_, step, message) in enumerate(timeline, start=1):
            event = RunEvent.objects.create(
                run=run, seq=seq, type=type_, step=step, message=message, data={}
            )
            RunEvent.objects.filter(pk=event.pk).update(
                created_at=created + timedelta(minutes=1, seconds=10 * seq)
            )

        bullets = []
        for n, line in enumerate(evidence[:6], start=1):
            bullets.append(
                {
                    "id": f"b{n}",
                    "text": line.text,
                    "evidence_ids": [str(line.id)],
                    "source_id": str(line.id),
                    "original_text": line.text,
                    "change": "none",
                    "note": "",
                }
            )
        content = {
            "sections": [
                {
                    "kind": "experience",
                    "items": [
                        {
                            "entry_id": str(evidence[0].entry_id),
                            "org": EXPERIENCE[0]["org"],
                            "title": EXPERIENCE[0]["title"],
                            "location": "Pune",
                            "start": EXPERIENCE[0]["start"],
                            "end": EXPERIENCE[0]["end"],
                            "bullets": bullets[:4],
                        },
                        {
                            "entry_id": str(evidence[4].entry_id),
                            "org": EXPERIENCE[1]["org"],
                            "title": EXPERIENCE[1]["title"],
                            "location": "Pune",
                            "start": EXPERIENCE[1]["start"],
                            "end": EXPERIENCE[1]["end"],
                            "bullets": bullets[4:6],
                        },
                    ],
                },
                {"kind": "projects", "items": []},
            ],
            "education": [
                {
                    "school": EDUCATION["org"],
                    "degree": EDUCATION["title"],
                    "field": EDUCATION["field"],
                    "start": EDUCATION["start"],
                    "end": EDUCATION["end"],
                    "score": EDUCATION["score"],
                }
            ],
            "skills": SKILLS,
            "achievements": [],
        }
        version = ResumeVersion.objects.create(
            user=user,
            job=job,
            run=run,
            status=ResumeVersion.Status.APPROVED,
            content=content,
            pages=1,
            # Only for the file name on the card: the demo's PDF link goes to one static
            # sample (DemoMiddleware), never to Storage.
            pdf_path="demo/"
            + _file_name("Asha Verma", company=spec["company"], role=spec["title"]),
            share_enabled=False,
            approved_at=created + timedelta(minutes=3),
        )

        company, title = spec["company"], spec["title"]
        why = "I built Django APIs on PostgreSQL and cut an endpoint's p95 from 1.2 s to 300 ms."
        drafts = [
            (
                OutreachDraft.Kind.CONNECTION_NOTE,
                "",
                f"Hi there, I'm Asha, a backend engineer in Pune. I'm applying for {title} at "
                f"{company} and would value a quick word about the team.",
                {"char_limit": 200, "premium": False, "shortened": []},
            ),
            (
                OutreachDraft.Kind.REFERRAL_REQUEST,
                "",
                f"Hi there, thanks for connecting. I've applied for {title} at {company}. "
                f"{why} If you think I'd fit, would you be open to referring me? "
                "My resume: [your share link]",
                {},
            ),
            (
                OutreachDraft.Kind.COLD_EMAIL,
                f"{title}: Asha Verma",
                f"Hi there,\n\nI'm applying for {title} at {company}. {why}\n\n"
                "Could we talk for 10 minutes this week?\n\nAsha",
                {"max_words": 120, "word_count": 42, "shortened": [], "why_me": True,
                 "why_me_line": why, "why_me_evidence_ids": [str(evidence[1].id)],
                 "why_me_left_out": ""},
            ),
        ]  # fmt: skip
        for kind, subject, body, meta in drafts:
            OutreachDraft.objects.create(
                user=user,
                job=job,
                run=run,
                kind=kind,
                subject=subject,
                body=body,
                char_count=len(body),
                meta=meta,
            )

        if "application" in spec:
            plan = spec["application"]
            _application(
                user, job, version, plan["days_ago"], plan["channels"], plan["status"],
                [(d, t, c) for d, t, c in plan["events"]], now,
            )  # fmt: skip

    past: dict[str, Any] = {}
    for company, title, days, channels, outcome, events in PAST:
        job = Job.objects.create(
            source=Job.Source.PASTE,
            owner=user,
            title=title,
            company=company,
            location_raw="Pune, India",
            description=(
                text := f"{title} at {company}. This is a sample job in Shortlist's demo."
            ),
            description_sha256=_sha256(text),
        )
        UserJob.objects.create(
            user=user, job=job, origin=UserJob.Origin.PASTE, status=UserJob.Status.APPLIED
        )
        Job.objects.filter(pk=job.pk).update(created_at=now - timedelta(days=days + 1))
        past[company] = _application(
            user, job, None, days, channels, outcome,
            [(d, t, channels[0] if t in ("applied", "email_sent", "referral_requested") else "")
             for d, t in events],
            now,
        )  # fmt: skip

    # The same texts the tracker sends (tracker/followups.py), on its default days.
    alpine, fourth = past["Alpine Ski House"], past["Fourth Coffee"]
    notes = [
        ("check", "Any reply from Alpine Ski House about the Junior Backend Engineer role? "
         "One tap tells us.", f"/applications/{alpine.id}/check", 3, False),
        ("closed", "No reply from Fourth Coffee in 21 days, so it's marked “No response”. "
         "You can reopen it anytime.", f"/applications/{fourth.id}", 7, True),
    ]  # fmt: skip
    for kind, text, url, days, read in notes:
        note = Notification.objects.create(
            user=user,
            kind=kind,
            text=text,
            url=url,
            read_at=now - timedelta(days=days) if read else None,
        )
        Notification.objects.filter(pk=note.pk).update(created_at=now - timedelta(days=days))
    return user


def _application(
    user: User,
    job: Any,
    version: Any,
    days_ago: int,
    channels: list[str],
    status: str,
    events: list[tuple[int, str, str]],
    now: datetime,
) -> Any:
    from shortlist.tracker import plan
    from shortlist.tracker.models import Application, ApplicationEvent

    applied_at = now - timedelta(days=days_ago)
    # One still waiting shows its next step, as a real one does.
    waiting = status == Application.Status.APPLIED
    step = plan.upcoming(applied_at, now, plan.DEFAULT_DAYS) if waiting else None
    callback = status in Application.CALLBACKS
    callback_day = next((d for d, t, _ in events if t in ("reply", "interview", "offer")), None)
    application = Application.objects.create(
        user=user,
        job=job,
        resume_version=version,
        applied_at=applied_at,
        channels=channels,
        status=status,
        next_action=step.action if step else "",
        next_action_at=step.at if step else None,
        callback_at=now - timedelta(days=callback_day) if callback and callback_day else None,
    )
    for days, type_, channel in events:
        ApplicationEvent.objects.create(
            application=application,
            type=type_,
            channel=channel,
            created_at=now - timedelta(days=days),
        )
    return application
