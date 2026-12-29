# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Two clicks at the same moment, and a job deleted while something is still being made
for it (common/locks.py reread, jobs/mine.py). Found on 2026-12-29 by a robot clicking
everything three times at once on a real Postgres: one bounce counted as three people's,
emails and replies were twice in the history, and saving broke once the job was gone.

`overtaken()` makes the overlap certain: the other click runs from start to end after
this one has loaded its row, and just before it locks it. Needs Postgres (CI)."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import respx
from django.test import Client
from django.utils import timezone

from shortlist.accounts.models import User
from shortlist.common import locks
from shortlist.emails import services as email_services
from shortlist.emails.models import EmailContact, MailForm
from shortlist.jobs import mine
from shortlist.jobs.models import Job, UserJob
from shortlist.outreach.models import OutreachDraft
from shortlist.outreach.views import ALREADY_ANSWERING
from shortlist.privacy import services as privacy
from shortlist.profiles import github
from shortlist.profiles.models import EvidenceItem, Profile
from shortlist.profiles.services import get_profile, import_github
from shortlist.referrers import exa, notes
from shortlist.referrers import services as referrers
from shortlist.referrers.models import ReferrerCandidate, ReferrerSearch
from shortlist.runs import ai_client
from shortlist.runs.models import Run
from shortlist.tracker import services as tracker
from shortlist.tracker import views as tracker_views
from shortlist.tracker.models import Application, ApplicationEvent

from .test_jobs import AI, make_run
from .test_outreach import REPLY, _approved
from .test_referrers import _notes_reply, found, job_for
from .test_referrers_exa import KEY, FakeExa

pytestmark = pytest.mark.django_db
Event = ApplicationEvent.Type


@pytest.fixture
def user() -> User:
    return User.objects.create_user("asha.twice@example.com")


@pytest.fixture
def signed_in(client: Client, user: User) -> Client:
    client.force_login(user)
    return client


def overtaken(monkeypatch: pytest.MonkeyPatch, other: Callable[[], object]) -> None:
    waiting, real = [other], locks.reread

    def reread(row: Any, *fields: str) -> bool:
        if waiting:
            waiting.pop()()
        return real(row, *fields)

    monkeypatch.setattr(locks, "reread", reread)


def twice(
    monkeypatch: pytest.MonkeyPatch, client: Client, user: User, url: str, data: dict[str, str]
) -> None:
    """The same button, pressed again while the first press is being answered."""
    second = Client()
    second.force_login(user)
    overtaken(monkeypatch, lambda: second.post(url, data))
    assert client.post(url, data).status_code in (200, 302)


def events(application: Application) -> list[str]:
    kinds = application.events.exclude(type=Event.APPLIED).values_list("type", flat=True)
    return sorted(kinds)


def applied(user: User, job: Job) -> Application:
    return tracker.apply(user, job, ["cold_apply"], now=timezone.now() - timedelta(days=6))[0]


def address(user: User, job: Job, person: ReferrerCandidate) -> EmailContact:
    return EmailContact.objects.create(
        user=user,
        job=job,
        candidate=person,
        email="meera.nair@northwind.example",
        full_name=person.full_name,
        source=EmailContact.Source.LIKELY,
        form="first.last",
    )


def test_an_email_marked_sent_twice_is_one_email(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = job_for(user)
    application, contact = applied(user, job), address(user, job, found(user, job)[0])
    twice(monkeypatch, signed_in, user, f"/jobs/{job.id}/emails/{contact.id}/sent", {"sent": "1"})
    assert events(application) == [Event.EMAIL_SENT]


def test_one_persons_bounce_counts_once(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two bounces rule a form of address out for everyone writing to that company."""
    job = job_for(user)
    contact = address(user, job, found(user, job)[0])
    url = f"/jobs/{job.id}/emails/{contact.id}/outcome"
    twice(monkeypatch, signed_in, user, url, {"outcome": "bounced"})
    assert MailForm.objects.get(domain="northwind.example", form="first.last").bounced == 1


def test_a_status_set_twice_is_in_the_history_once(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = applied(user, job_for(user))
    url = f"/applications/{application.id}/status"
    twice(monkeypatch, signed_in, user, url, {"status": "replied"})
    assert events(application) == [Event.REPLY]


@pytest.mark.parametrize("answer", ["replied", "no_reply"])
def test_a_check_answered_twice_is_one_answer(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    application = applied(user, job_for(user))
    url = f"/applications/{application.id}/check"
    twice(monkeypatch, signed_in, user, url, {"answer": answer})
    said = [Event.CHECK_ANSWERED] + ([Event.REPLY] if answer == "replied" else [])
    assert events(application) == sorted(said)
    # The same answer another day is a new one.
    later = timezone.now() + timedelta(days=1)
    tracker.answer_check(Application.objects.get(pk=application.pk), answer, now=later)
    assert events(application).count(Event.CHECK_ANSWERED) == 2


def test_no_reply_yet_doesnt_bring_back_the_plan_of_a_decided_application(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = applied(user, job_for(user))
    other = Application.objects.get(pk=application.pk)
    overtaken(monkeypatch, lambda: tracker.set_status(other, Application.Status.INTERVIEW))
    signed_in.post(f"/applications/{application.id}/check", {"answer": "no_reply"})
    application.refresh_from_db()
    assert (application.status, application.next_action) == (Application.Status.INTERVIEW, "")
    assert application.next_action_at is None


def test_a_request_accepted_twice_is_one_step(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = job_for(user)
    application, person = applied(user, job), found(user, job)[0]
    url = f"/jobs/{job.id}/referrers/{person.id}/status"
    twice(monkeypatch, signed_in, user, url, {"status": "accepted"})
    assert events(application) == [Event.REQUEST_ACCEPTED]


def test_a_follow_up_and_the_jobs_own_email_are_sent_once(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_job, run, _ = _approved(user)
    application = applied(user, user_job.job)
    common = {"user": user, "job": user_job.job, "body": "Hi there"}
    OutreachDraft.objects.create(**common, run=run, kind=OutreachDraft.Kind.COLD_EMAIL)
    draft = OutreachDraft.objects.create(
        **common,
        kind=OutreachDraft.Kind.FOLLOWUP_EMAIL,
        meta={"application_id": str(application.id), "round": 1},
    )
    url = f"/applications/{application.id}/followups/{draft.id}/sent"
    twice(monkeypatch, signed_in, user, url, {})
    assert events(application) == [Event.FOLLOWUP_SENT]
    monkeypatch.undo()
    twice(monkeypatch, signed_in, user, f"/jobs/{user_job.job_id}/email-sent", {})
    assert events(application) == sorted([Event.FOLLOWUP_SENT, Event.EMAIL_SENT])


def test_buttons_and_a_delete_lock_in_the_same_order(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Request sent" locked the person, then the application, and "Delete this job" the
    other way round: each waited for the other until Postgres broke one off. Now the
    user's job row comes first everywhere, so the second one waits there."""
    order: list[str] = []
    real_has, real_reread = mine.still_has, locks.reread

    def still_has(user_id: UUID, job_id: UUID) -> bool:
        order.append("job")
        return real_has(user_id, job_id)

    def reread(row: Any, *fields: str) -> bool:
        order.append(type(row).__name__)
        return real_reread(row, *fields)

    monkeypatch.setattr(mine, "still_has", still_has)
    monkeypatch.setattr(email_services, "still_has", still_has)
    monkeypatch.setattr(locks, "reread", reread)
    user_job, run, _ = _approved(user)
    job = user_job.job
    application, person = applied(user, job), found(user, job)[0]
    contact = address(user, job, person)
    common = {"user": user, "job": job, "body": "Hi there"}
    OutreachDraft.objects.create(**common, run=run, kind=OutreachDraft.Kind.COLD_EMAIL)
    draft = OutreachDraft.objects.create(**common, kind=OutreachDraft.Kind.FOLLOWUP_EMAIL)
    for url, data in (
        (f"/jobs/{job.id}/emails/{contact.id}/sent", {"sent": "1"}),
        (f"/jobs/{job.id}/emails/{contact.id}/outcome", {"outcome": "bounced"}),
        (f"/jobs/{job.id}/referrers/{person.id}/status", {"status": "request_sent"}),
        (f"/jobs/{job.id}/email-sent", {}),
        (f"/applications/{application.id}/followups/{draft.id}/sent", {}),
    ):
        order.clear()
        assert signed_in.post(url, data).status_code in (200, 302), url
        assert order[0] == "job", url
        assert len(order) > 1, url


def test_two_channels_added_at_once_both_stay(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    job = job_for(user)
    application = applied(user, job)

    def add(channel: str, event: str) -> None:
        tracker.record(user, job, channel=channel, event=event, data={})

    overtaken(monkeypatch, lambda: add("referral", Event.REFERRAL_REQUESTED))
    add("email", Event.EMAIL_SENT)
    application.refresh_from_db()
    assert sorted(application.channels) == ["cold_apply", "email", "referral"]


def test_a_second_click_on_answers_doesnt_write_them_again(signed_in: Client, user: User) -> None:
    user_job, _, _ = _approved(user)
    url = f"/jobs/{user_job.job_id}/answers"
    with locks.held("answers", user.pk, user_job.job_id), respx.mock:  # the first click's
        body = signed_in.post(url, {"questions": "Why?"}).content.decode()
    assert ALREADY_ANSWERING in body and "Why?</textarea>" in body  # still there to send


# --- The job is deleted while something is made for it ---


def test_applying_to_a_job_just_deleted_is_a_404(
    signed_in: Client, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = job_for(user)
    deleted_after(monkeypatch, tracker_views, "latest_approved", user, job)
    assert signed_in.post(f"/jobs/{job.id}/applied", {"channels": "email"}).status_code == 404
    assert not Application.objects.filter(user=user).exists()


def shared(user: User) -> Job:
    """An EarlyBird job: other users have it too, so it stays when one deletes theirs."""
    job = job_for(user)
    Job.objects.filter(pk=job.pk).update(owner=None, eb_posting_id=str(uuid4()), source="earlybird")
    job.refresh_from_db()
    return job


def remove(user: User, job: Job) -> None:
    privacy.delete_job(user, UserJob.objects.get(user=user, job=job), timezone.now())


def deleted_after(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, user: User, job: Job
) -> None:
    """The user deletes the job just as this call comes back with its answer."""
    real = getattr(module, name)

    def call(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        remove(user, job)
        return out

    monkeypatch.setattr(module, name, call)


@pytest.mark.parametrize("make", [job_for, shared])
def test_people_found_for_a_deleted_job_arent_kept_but_their_cost_is(
    user: User, make: Callable[[User], Job], settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.EXA_API_KEY, settings.EXA_MONTHLY_BUDGET_USD = KEY, 9.0
    job = make(user)
    deleted_after(monkeypatch, referrers, "_run_asks", user, job)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(exa.URL).mock(side_effect=FakeExa())
        assert referrers.find(user, job).error == ""
    assert not ReferrerCandidate.objects.filter(user=user).exists()
    search = ReferrerSearch.objects.get(user=user)
    assert search.job_id is None and search.cost_usd_micros == 28_000


@pytest.mark.parametrize("make", [job_for, shared])
def test_notes_and_answers_for_a_deleted_job_arent_kept(
    signed_in: Client, user: User, make: Callable[[User], Job], monkeypatch: pytest.MonkeyPatch
) -> None:
    job = make(user)
    todos = notes.todo(list(found(user, job)), {}, "")
    deleted_after(monkeypatch, ai_client, "person_notes", user, job)
    with respx.mock:
        respx.post(f"{AI}/v1/outreach/people").mock(side_effect=_notes_reply)
        assert notes.write(user, job, todos, "")
    monkeypatch.undo()
    job = make(user)
    deleted_after(monkeypatch, ai_client, "answer_questions", user, job)
    with respx.mock:
        respx.post(f"{AI}/v1/answers").respond(json=REPLY)
        response = signed_in.post(f"/jobs/{job.id}/answers", {"questions": "Why?"})
    assert response.status_code == 200
    assert not OutreachDraft.objects.filter(user=user).exists()


def test_a_job_deleted_twice_gives_its_free_run_back_once(user: User) -> None:
    run = make_run(user, job_for(user), status=Run.Status.FAILED)
    Run.objects.filter(pk=run.pk).update(trial_reserved=True)
    left = get_profile(user).trial_runs_left
    row = UserJob.objects.get(user=user, job=run.job)
    stale = UserJob.objects.select_related("job").get(pk=row.pk)
    privacy.delete_job(user, row, timezone.now())
    privacy.delete_job(user, stale, timezone.now())
    assert Profile.objects.get(user=user).trial_runs_left == left + 1


def test_github_imported_twice_at_once_adds_everything_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = "https://github.com/asha/kirana"
    items = [github.GitHubItem(source="github_repo", text="kirana: Python", url=repo)]
    nested = [True]

    def fetch(*args: Any) -> Any:
        if nested:
            nested.pop()
            import_github(user, "asha")
        return items

    monkeypatch.setattr(github, "fetch_items", fetch)
    assert import_github(user, "asha").kept == 1
    assert EvidenceItem.objects.filter(user=user, archived_at__isnull=True).count() == 1
