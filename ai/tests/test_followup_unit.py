# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Follow-ups (spec 3.11, Appendix C, Appendix D): the checks on a model-written
follow-up, the template fallback, and the endpoint web's daily task calls."""

import json
import uuid
from importlib.resources import files
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shortlist_ai.jobs import store as job_store
from shortlist_ai.llm import FakeLLM, LLMRateLimited
from shortlist_ai.outreach import drafts, followup, people, templates

from .conftest import service_headers
from .test_outreach_unit import account, stub_quota

JOB = job_store.JobRow(
    uuid.UUID("0193a0b4-7a51-7cc0-8000-000000000004"),
    "Backend Engineer",
    "Acme",
    "Pune",
    "A job.",
    {"job_id": "R-1234"},
    "",
)
SENDER = drafts.Sender(name="Asha Verma", brief="Ex-SDE Intern @UKG")
LINK = "https://shortlist-test.vercel.app/r/abcdefghijklmnopqrstuv"
GOOD = (
    "Hi {first_name}, I applied for the {role} role at {company} last week and wanted to "
    "follow up. I'd be glad to share anything else that helps. Resume: {resume_link}. Thanks!"
)
APPENDIX_C = templates.defaults()["followup"]


def sample(first_name: str = "there", link: str = LINK) -> dict[str, str]:
    return followup.given_for(SENDER, JOB, link, first_name)


# --- What a model-written follow-up must be ---


def test_a_good_follow_up_passes() -> None:
    assert followup.problems(GOOD, sample()) == []


def test_the_fake_reply_passes_too() -> None:
    """LLM_MODE=fake (local development, the CI smoke test) must give a usable one."""
    raw = (files("shortlist_ai") / "fake_replies" / "followup.json").read_text("utf-8")
    assert followup.problems(json.loads(raw)["message"], sample()) == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (GOOD.replace("{company}", "the company"), "It doesn't use {company}."),
        (GOOD.replace("{role}", "this"), "It doesn't use {role}."),
        (GOOD.replace("Hi {first_name}", "Hello"), "It doesn't use {first_name}."),
        (GOOD + " {phone}", "It has placeholders we don't fill."),
        (GOOD + " See https://asha.dev", "It has a link or an address."),
        (GOOD + " Mail me at asha@example.com", "It has a link or an address."),
        (GOOD + " I have 3 years of Go.", "It has a number."),
        (GOOD + " I'm still waiting.", 'It says "still waiting".'),
        (GOOD + " This is urgent.", 'It says "urgent".'),
        (GOOD + " I'm passionate about it.", 'It uses "passionate".'),
        (GOOD + " } ", "It has stray braces."),
        (GOOD + " really" * 31, "It's over 60 words."),  # GOOD fills to 30 words
    ],
)
def test_what_rules_a_follow_up_out(text: str, problem: str) -> None:
    assert problem in followup.problems(text, sample())


def test_each_person_gets_their_name_and_the_job() -> None:
    body = followup.fill(GOOD, sample("Meera"))
    assert body.startswith("Hi Meera, I applied for the Backend Engineer role at Acme")
    assert body.endswith(f"Resume: {LINK}. Thanks!")


def test_without_a_link_the_resume_label_goes_too() -> None:
    body = followup.fill(APPENDIX_C, sample(link=""))
    assert "Resume" not in body and "{" not in body
    assert body.startswith("Hi there, just following up on my application for the Backend")


# --- Model or template ---


async def test_the_model_writes_it_when_allowed() -> None:
    llm = FakeLLM({"followup": [{"message": GOOD}]})
    written = await followup.write(llm, JOB, 1, use_llm=True, template=APPENDIX_C, sample=sample())
    assert (written.text, written.source, written.model) == (GOOD, "ai", "fake")
    task, system, user = llm.calls[0]
    assert task == "followup" and "at most 60 words" in system
    assert "Backend Engineer at Acme" in user and "Round 1" in user
    assert "Asha" not in user and "Meera" not in user  # nobody's name reaches the model


async def test_the_last_round_says_so() -> None:
    llm = FakeLLM({"followup": [{"message": GOOD}]})
    await followup.write(llm, JOB, 2, use_llm=True, template=APPENDIX_C, sample=sample())
    assert "Round 2" in llm.calls[0][2] and "last follow-up" in llm.calls[0][2]


@pytest.mark.parametrize(
    "reply",
    [
        {"message": GOOD + " I have 3 years of Go."},  # fails a check
        {"message": None},  # nothing written
        LLMRateLimited(),  # the model is busy
    ],
)
async def test_anything_wrong_means_the_template(reply: Any) -> None:
    llm = FakeLLM({"followup": [reply]})
    written = await followup.write(llm, JOB, 1, use_llm=True, template=APPENDIX_C, sample=sample())
    assert (written.text, written.source) == (APPENDIX_C, "template")


async def test_without_the_model_it_is_the_template() -> None:
    llm = FakeLLM()
    written = await followup.write(llm, JOB, 1, use_llm=False, template=APPENDIX_C, sample=sample())
    assert (written.text, written.source) == (APPENDIX_C, "template")
    assert llm.calls == []


# --- The endpoint ---


@pytest.fixture
def stubbed(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    world: dict[str, Any] = {"job": JOB, "sender": SENDER}
    stub_quota(monkeypatch, world)

    async def job_for_user(*_args: Any) -> Any:
        return world["job"]

    async def sender(*_args: Any) -> drafts.Sender:
        return world["sender"]

    async def share_link(*_args: Any) -> str:
        return LINK

    monkeypatch.setattr(job_store, "job_for_user", job_for_user)
    monkeypatch.setattr(drafts, "sender", sender)
    monkeypatch.setattr(people, "share_link", share_link)
    app.state.db = object()
    world["llm"] = app.state.llm = FakeLLM()
    return world


BODY: dict[str, Any] = {
    "user_id": "0193a0b4-7a51-7cc0-8000-000000000003",
    "job_id": "0193a0b4-7a51-7cc0-8000-000000000004",
    "round": 1,
    "people": [
        {"id": "0193a0b4-7a51-7cc0-8000-0000000000a1", "first_name": "Meera"},
        {"id": "0193a0b4-7a51-7cc0-8000-0000000000a2", "first_name": ""},
    ],
}


def post(client: TestClient, body: dict[str, Any]) -> Any:
    return client.post("/v1/followups/draft", json=body, headers=service_headers())


def test_the_model_writes_it_while_the_budget_lasts(
    client: TestClient, stubbed: dict[str, Any]
) -> None:
    stubbed["llm"].add("followup", {"message": GOOD})
    response = post(client, BODY)
    assert response.status_code == 200
    data = response.json()
    assert (data["source"], data["model"]) == ("ai", "fake")
    meera, unnamed = data["drafts"]
    assert meera["id"] == BODY["people"][0]["id"]
    assert meera["body"].startswith("Hi Meera, I applied for the Backend Engineer role at Acme")
    assert unnamed["body"].startswith("Hi there,")
    assert meera["word_count"] == templates.words(meera["body"]) <= followup.MAX_WORDS


@pytest.mark.parametrize(
    ("who", "left"),
    [
        (account(), (0, 800)),  # Shortlist's key: today's budget is used up
        (account("invalid"), (400, 800)),  # their key stopped working
    ],
)
def test_otherwise_it_is_their_template(
    client: TestClient, stubbed: dict[str, Any], who: Any, left: tuple[int, int]
) -> None:
    stubbed["account"], stubbed["left"] = who, left
    custom = "Hi {first_name}, any news on the {role} role? Thanks, {my_name}"
    stubbed["sender"] = drafts.Sender(name="Asha Verma", templates={"followup": custom})
    data = post(client, BODY).json()
    assert data["source"] == "template" and stubbed["llm"].calls == []
    expected = "Hi Meera, any news on the Backend Engineer role? Thanks, Asha Verma"
    assert data["drafts"][0]["body"] == expected


def test_follow_ups_need_the_users_own_job(client: TestClient, stubbed: dict[str, Any]) -> None:
    stubbed["account"] = None
    assert post(client, BODY).status_code == 404
    stubbed["account"], stubbed["job"] = account(), None  # gone between the two reads
    assert post(client, BODY).status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"round": 3}, {"round": 0}, {"people": []}, {"people": [{"id": str(uuid.uuid4())}] * 11}],
)
def test_bad_requests_are_refused(
    client: TestClient, stubbed: dict[str, Any], change: dict[str, Any]
) -> None:
    assert post(client, {**BODY, **change}).status_code == 422


def test_only_web_may_ask(client: TestClient, stubbed: dict[str, Any]) -> None:
    assert client.post("/v1/followups/draft", json=BODY).status_code == 401
