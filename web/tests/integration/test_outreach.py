# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Messages (spec 3.8): the Settings page, the default brief, the job page's Messages
card and application answers. Nobody sees another user's drafts. The AI service is
mocked with respx. Needs Postgres (CI)."""

import json
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import ratelimit
from shortlist.common.models import RateCounter
from shortlist.keys import services as keys
from shortlist.outreach import brief, templates
from shortlist.outreach.models import OutreachDraft
from shortlist.profiles.models import EvidenceItem, Profile, ProfileEntry
from shortlist.profiles.services import get_profile
from shortlist.resumes.models import ResumeVersion
from shortlist.runs.models import Run

from .test_jobs import AI
from .test_resumes import _resume

pytestmark = pytest.mark.django_db

NOTE = (
    "Hi there, I've applied for Northwind Labs's Backend Engineer role in Pune. "
    "SDE Intern @Ledgerly. Would you consider my profile?"
)
EMAIL = (
    "Hi there,\n\nI've applied for the Backend Engineer role at Northwind Labs. "
    "I built Django REST APIs for 2,000 merchants.\n\nSDE Intern @Ledgerly\n\n"
    "Resume: https://shortlist.example/r/Tk9fUkVBTF9UT0tFTl8xMg\n\nThanks,\nAsha Verma"
)


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.outreach@example.com")


@pytest.fixture
def other() -> User:
    return User.objects.create_user("bob.outreach@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def _approved(user: User) -> tuple[Any, Run, ResumeVersion]:
    return _resume(user, run_status=Run.Status.COMPLETED, status=ResumeVersion.Status.APPROVED)


def _drafts(user: User, run: Run, *, shortened: list[str] | None = None) -> None:
    common = {"user": user, "job_id": run.job_id, "run": run}
    OutreachDraft.objects.create(
        **common,
        kind=OutreachDraft.Kind.CONNECTION_NOTE,
        body=NOTE,
        char_count=len(NOTE),
        meta={"char_limit": 200, "premium": False, "shortened": shortened or []},
    )
    OutreachDraft.objects.create(
        **common,
        kind=OutreachDraft.Kind.REFERRAL_REQUEST,
        body="Hi there, Could you please refer me for this job, it would be a great help.",
    )
    OutreachDraft.objects.create(
        **common,
        kind=OutreachDraft.Kind.COLD_EMAIL,
        subject="Backend Engineer application — Asha Verma",
        body=EMAIL,
        char_count=len(EMAIL),
        meta={"max_words": 120, "word_count": len(EMAIL.split()), "shortened": [], "why_me": True},
    )


# The Settings page -------------------------------------------------------------------


def _experience(user: User, title: str, org: str, end: str, order: int) -> None:
    ProfileEntry.objects.create(
        user=user,
        kind=ProfileEntry.Kind.EXPERIENCE,
        org=org,
        title=title,
        end_date=end,
        sort_order=order,
    )


def _pr(user: User, owner: str, n: int) -> None:
    EvidenceItem.objects.create(
        user=user,
        source=EvidenceItem.Source.GITHUB_PR,
        source_ref=f"https://github.com/{owner}/repo/pull/{n}",
        url=f"https://github.com/{owner}/repo/pull/{n}",
        text=f"Merged PR in {owner}/repo: fix {n}",
    )


def test_the_default_brief_comes_from_jobs_and_open_source_work(user: User) -> None:
    profile = get_profile(user)
    Profile.objects.filter(pk=profile.pk).update(github_username="asha")
    profile.refresh_from_db()
    _experience(user, "SDE Intern", "UKG", "Jun 2025", 0)
    _experience(user, "Backend Intern", "Ledgerly", "Present", 1)
    _experience(user, "Tutor", "School", "2023", 2)  # only two jobs
    _pr(user, "apple", 1)
    _pr(user, "nestjs", 2)
    _pr(user, "Apple", 3)  # the same owner
    _pr(user, "asha", 4)  # their own repo isn't open-source contribution
    assert brief.generate(user, profile) == (
        "Ex-SDE Intern @UKG | Backend Intern @Ledgerly | Open-source contributor @apple, @nestjs"
    )


def test_with_no_jobs_the_brief_is_the_degree(user: User) -> None:
    profile = get_profile(user)
    profile.degree, profile.college_name = "B.Tech ECE", "BIT Mesra"
    assert brief.generate(user, profile) == "B.Tech ECE @BIT Mesra"
    assert brief.ensure(user, profile) == "B.Tech ECE @BIT Mesra"
    assert Profile.objects.get(pk=profile.pk).brief_line == "B.Tech ECE @BIT Mesra"
    profile.degree = "M.Tech"
    assert brief.ensure(user, profile) == "B.Tech ECE @BIT Mesra"  # set once, then kept


def _aged(user: User, days: int) -> None:
    ProfileEntry.objects.filter(user=user).update(created_at=timezone.now() - timedelta(days=days))


def _past_month(back: int) -> str:
    """A month gone by, as a resume writes it."""
    today = timezone.localdate()
    months = today.year * 12 + today.month - 1 - back
    return f"{date(months // 12, months % 12 + 1, 1):%b %Y}"


def test_a_default_brief_says_ex_once_the_job_ends(user: User) -> None:
    """Written while the internship was on, it went on calling it current in every
    message for months after."""
    profile = get_profile(user)
    _experience(user, "SDE Intern", "UKG", _past_month(1), 0)
    _aged(user, 100)
    Profile.objects.filter(pk=profile.pk).update(brief_line="SDE Intern @UKG")
    profile.refresh_from_db()
    assert brief.ensure(user, profile) == "Ex-SDE Intern @UKG"
    assert Profile.objects.get(pk=profile.pk).brief_line == "Ex-SDE Intern @UKG"


@pytest.mark.parametrize("own", ["SDE at UKG, open to work", "SDE Intern @UKG | Python"])
def test_the_users_own_brief_is_left_alone(user: User, own: str) -> None:
    profile = get_profile(user)
    _experience(user, "SDE Intern", "UKG", _past_month(1), 0)
    _aged(user, 100)
    profile.brief_line = own
    assert brief.ensure(user, profile) == own


def test_a_job_already_over_when_saved_was_the_users_edit(user: User) -> None:
    """The default said "Ex-" from the start: without it, the user took it out."""
    profile = get_profile(user)
    _experience(user, "SDE Intern", "UKG", _past_month(5), 0)
    profile.brief_line = "SDE Intern @UKG"
    assert brief.ensure(user, profile) == "SDE Intern @UKG"


def test_settings_needs_sign_in(client: Client) -> None:
    response = client.get(reverse("settings"))
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


def test_settings_shows_the_brief_and_the_templates(signed_in: Client, user: User) -> None:
    _experience(user, "SDE Intern", "UKG", "Jun 2025", 0)
    body = signed_in.get(reverse("settings")).content.decode()
    assert 'value="Ex-SDE Intern @UKG"' in body
    assert "LinkedIn connection note" in body and 'data-count-for="id_connection_note"' in body
    assert "I&#x27;ve applied for {company}&#x27;s {role} role in {location}." in body
    assert 'src="/static/js/outreach.js"' in body


def _post(signed_in: Client, **overrides: str) -> Any:
    data = {"brief_line": "SDE Intern @UKG", **templates.defaults(), **overrides}
    return signed_in.post(reverse("settings"), data)


def test_saving_settings_keeps_only_changed_templates(signed_in: Client, user: User) -> None:
    response = _post(
        signed_in, linkedin_premium="on", followup="Hi {first_name}, any news on {role}?"
    )
    assert response.status_code == 302
    profile = get_profile(user)
    assert profile.linkedin_premium is True and profile.brief_line == "SDE Intern @UKG"
    assert profile.templates == {"followup": "Hi {first_name}, any news on {role}?"}


def test_unknown_placeholders_are_refused_and_nothing_is_saved(
    signed_in: Client, user: User
) -> None:
    response = _post(signed_in, connection_note="Hi {firstname}!")
    assert response.status_code == 200
    assert "We don&#x27;t know {firstname}." in response.content.decode()
    assert get_profile(user).templates == {}


def test_an_empty_brief_is_written_again(signed_in: Client, user: User) -> None:
    _experience(user, "SDE Intern", "UKG", "Present", 0)
    _post(signed_in, brief_line="  ")
    assert get_profile(user).brief_line == "SDE Intern @UKG"


def test_reset_puts_the_templates_back(signed_in: Client, user: User) -> None:
    profile = get_profile(user)  # the profile row exists before the update
    Profile.objects.filter(pk=profile.pk).update(templates={"followup": "x"}, brief_line="Mine")
    response = signed_in.post(reverse("settings"), {"action": "reset"})
    assert response.status_code == 302
    profile = get_profile(user)
    assert profile.templates == {} and profile.brief_line == "Mine"


# The Messages card -------------------------------------------------------------------


def test_the_job_page_shows_the_messages(signed_in: Client, user: User) -> None:
    user_job, run, _ = _approved(user)
    _drafts(user, run, shortened=["left out the location", "shortened your brief"])
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert "Your messages" in page
    assert "Hi there, I&#x27;ve applied for Northwind Labs&#x27;s Backend Engineer" in page
    assert "These aren't written to anyone yet, so they start “Hi there”." in page
    assert "To fit 200 characters, we left out the location and shortened your brief." in page
    assert "Free LinkedIn allows only 5 notes a month." in page
    assert 'value="Backend Engineer application — Asha Verma"' in page
    assert f'data-messages-url="{reverse("job_messages", args=[user_job.job_id])}"' in page
    assert 'src="/static/js/outreach.js"' in page
    gmail = page.split("data-gmail>Open in Gmail")[0].rsplit('href="', 1)[1].split('"', 1)[0]
    gmail = gmail.replace("&amp;", "&")
    assert gmail.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=&su=")
    assert len(gmail) < 2000
    query = parse_qs(urlparse(gmail).query)
    assert query["su"] == ["Backend Engineer application — Asha Verma"]
    assert query["body"] == [EMAIL]
    assert 'href="mailto:?subject=' in page


def test_the_card_uses_the_latest_approved_resumes_drafts(signed_in: Client, user: User) -> None:
    user_job, run, _ = _approved(user)
    _drafts(user, run)
    old = Run.objects.create(
        user=user, job=user_job.job, billing=Run.Billing.OWNER, status="completed", thread_id="o"
    )
    OutreachDraft.objects.create(
        user=user, job=user_job.job, run=old, kind="connection_note", body="An older note"
    )
    body = signed_in.get(reverse("job_messages", args=[user_job.job_id])).content.decode()
    assert "Northwind Labs&#x27;s Backend Engineer" in body and "An older note" not in body


def test_an_approval_from_before_messages_says_what_to_do(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    body = signed_in.get(reverse("job_messages", args=[user_job.job_id])).content.decode()
    assert "approved before Shortlist wrote messages" in body
    assert "Open in Gmail" not in body


def test_no_approved_resume_means_no_card(signed_in: Client, user: User) -> None:
    user_job, _, _ = _resume(user)  # still a draft
    body = signed_in.get(reverse("job_messages", args=[user_job.job_id])).content.decode()
    assert body.strip() == ""


def test_answers_dont_wait_for_an_approved_resume(signed_in: Client, user: User) -> None:
    """Answers come from the evidence and the job post, so a fit check that stopped
    (or a resume not approved yet) doesn't hide them."""
    user_job, _, _ = _resume(user)  # still a draft
    page = signed_in.get(reverse("job_detail", args=[user_job.job_id])).content.decode()
    assert "Your messages" not in page
    assert 'id="answers-heading"' in page and "Draft answers" in page
    # The card a button was pressed in keeps its place when one above is redrawn.
    for card in ("referrers", "emails"):
        assert f'<div id="{card}" data-keep-place>' in page


def test_messages_with_a_name_dont_explain_hi_there(signed_in: Client, user: User) -> None:
    user_job, run, _ = _approved(user)
    _drafts(user, run)
    OutreachDraft.objects.filter(user=user).update(body="Hello team, I've applied.")
    body = signed_in.get(reverse("job_messages", args=[user_job.job_id])).content.decode()
    assert "Your messages" in body and "aren't written to anyone yet" not in body


def test_nobody_else_sees_the_messages(client: Client, user: User, other: User) -> None:
    user_job, run, _ = _approved(user)
    _drafts(user, run)
    client.force_login(other)
    assert client.get(reverse("job_messages", args=[user_job.job_id])).status_code == 404
    assert (
        client.post(
            reverse("job_answers", args=[user_job.job_id]), {"questions": "Why?"}
        ).status_code
        == 404
    )


def test_the_job_page_fills_in_the_brief(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    _experience(user, "SDE Intern", "UKG", "Present", 0)
    signed_in.get(reverse("job_detail", args=[user_job.job_id]))
    assert get_profile(user).brief_line == "SDE Intern @UKG"


def test_messages_drop_a_revoked_resume_link(signed_in: Client, user: User) -> None:
    user_job, run, version = _approved(user)
    _drafts(user, run)
    assert version.share_token
    link = f"/r/{version.share_token}"
    messages = reverse("job_messages", args=[user_job.job_id])
    assert link in signed_in.get(messages).content.decode()

    reply = signed_in.post(reverse("resume_revoke", args=[version.id]))
    assert reply["HX-Trigger"] == "share-revoked"  # run.js loads the messages again

    body = signed_in.get(messages).content.decode()
    assert version.share_token not in body and "Resume:" not in body
    assert "2,000 merchants." in body  # the rest is as it was written
    stored = OutreachDraft.objects.get(run=run, kind=OutreachDraft.Kind.COLD_EMAIL)
    assert stored.body == EMAIL


# Application answers -----------------------------------------------------------------

REPLY = {
    "answers": [
        {
            "question": "Describe an API you built.",
            "answer": "I built Django REST APIs for 2,000 merchants.",
            "insufficient": False,
            "evidence_ids": ["0193a0b4-7a51-7cc0-8000-000000000001"],
            "note": "",
        },
        {
            "question": "What's your notice period?",
            "answer": "",
            "insufficient": True,
            "evidence_ids": [],
            "note": "You haven't shown this anywhere — answer yourself or add a note to your "
            "profile.",
        },
    ],
    "model": "fake",
}


def test_answers_are_drafted_saved_and_shown(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    questions = "Describe an API you built.\nWhat's your notice period?"
    with respx.mock:
        route = respx.post(f"{AI}/v1/answers").respond(json=REPLY)
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]), {"questions": questions}
        )
    assert response.status_code == 200
    sent = json.loads(route.calls[0].request.content)
    assert sent == {
        "user_id": str(user.pk),
        "job_id": str(user_job.job_id),
        "questions": ["Describe an API you built.", "What's your notice period?"],
    }
    assert route.calls[0].request.headers["Authorization"].startswith("Bearer ")
    body = response.content.decode()
    assert "I built Django REST APIs for 2,000 merchants.</textarea>" in body
    assert "You haven&#x27;t shown this anywhere — answer yourself" in body
    assert "8 / 80 words" in body
    saved = list(OutreachDraft.objects.filter(user=user, kind="application_answer").order_by("id"))
    assert [d.meta["insufficient"] for d in saved] == [False, True]
    assert saved[0].body.startswith("I built") and saved[1].body == ""
    assert saved[0].run_id is None and saved[0].job_id == user_job.job_id


WHY = (
    "Rightsline builds rights management software, and I like work where the data has to be "
    "right: I built Django REST APIs for 2,000 merchants."
)


def test_why_us_and_stated_limits_are_shown(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    reply = {
        "answers": [
            {
                "question": "Why do you want to join us? (150 words)",
                "answer": WHY,
                "insufficient": False,
                "evidence_ids": ["0193a0b4-7a51-7cc0-8000-000000000001"],
                "note": "",
                "word_limit": 150,
                "char_limit": None,
            },
            {
                "question": "Summary (300 characters)",
                "answer": "I build APIs.",
                "insufficient": False,
                "evidence_ids": ["0193a0b4-7a51-7cc0-8000-000000000001"],
                "note": "",
                "word_limit": 42,
                "char_limit": 300,
            },
        ],
        "model": "fake",
    }
    with respx.mock:
        respx.post(f"{AI}/v1/answers").respond(json=reply)
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]),
            {"questions": "Why do you want to join us? (150 words)\nSummary (300 characters)"},
        )
    body = response.content.decode()
    assert f"{len(WHY.split())} / 150 words" in body and 'data-word-limit="150"' in body
    assert "13 / 300</span>" in body and 'data-limit="300"' in body
    saved = OutreachDraft.objects.filter(user=user, kind="application_answer").order_by("id")
    assert [(d.meta["word_limit"], d.meta["char_limit"]) for d in saved] == [(150, None), (42, 300)]


def test_a_failed_answer_call_isnt_counted(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    with respx.mock:
        respx.post(f"{AI}/v1/answers").respond(
            403, json={"detail": "Application answers are open to test accounts only for now."}
        )
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]), {"questions": "Why?"}
        )
    body = response.content.decode()
    assert "open to test accounts only for now." in body and 'role="alert"' in body
    assert not OutreachDraft.objects.filter(user=user, kind="application_answer").exists()
    counter = RateCounter.objects.filter(user=user, bucket="answers").first()
    assert counter is None or counter.count == 0


def test_answers_have_a_daily_limit(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    for _ in range(ratelimit.APPLICATION_ANSWERS.max_hits):
        ratelimit.hit(user, ratelimit.APPLICATION_ANSWERS)
    with respx.mock(assert_all_called=False):
        route = respx.post(f"{AI}/v1/answers").respond(json=REPLY)
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]), {"questions": "Why?"}
        )
        assert not route.called
    assert "drafted answers 10 times today" in response.content.decode()
    assert "Add your free Gemini key" in response.content.decode()


def test_your_own_gemini_key_lifts_the_daily_answers_limit(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    for _ in range(ratelimit.APPLICATION_ANSWERS.max_hits):
        ratelimit.hit(user, ratelimit.APPLICATION_ANSWERS)
    keys.save(user, "gemini", "gemini-own-key-not-real-1234", now=timezone.now())
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(f"{AI}/v1/answers").respond(json=REPLY)
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]), {"questions": "Why?"}
        )
    assert route.called and response.status_code == 200
    assert "drafted answers 10 times today" not in response.content.decode()


def test_a_bad_form_doesnt_reach_the_ai_service(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    with respx.mock(assert_all_called=False):
        route = respx.post(f"{AI}/v1/answers").respond(json=REPLY)
        response = signed_in.post(
            reverse("job_answers", args=[user_job.job_id]),
            {"questions": "\n".join(f"Q{n}?" for n in range(6))},
        )
        assert not route.called
    assert "at most 5 questions" in response.content.decode()
