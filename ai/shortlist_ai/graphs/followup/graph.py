"""The follow-up agent (spec 3.11):

    load → decide ─┬─ draft (the model; falls back to the template) ─┬─ fill → END
                   └─ template ──────────────────────────────────────┘

Web collects what's due each morning and decides, by its rules, who gets a follow-up
(the people the user emailed or asked for a referral). It sends those people's ids and
first names here, gets the messages back, stores them and notifies the user. Only the
`draft` node uses AI.

`decide` follows the same rule as tailoring until trials and the daily budget arrive
(Block 9): the model for staff (ADMIN_EMAILS), the user's follow-up template for
everyone else. A model error or a message that fails a check also means the template,
so a follow-up is always ready.

No checkpointer: it's one short pass, and asking again writes it again.
"""

from dataclasses import dataclass
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from ...db import Database
from ...jobs import store as job_store
from ...jobs.store import JobRow
from ...llm import LLMClient
from ...outreach import drafts, followup, people, templates
from ...runs import store as run_store


@dataclass(frozen=True)
class Deps:
    db: Database
    llm: LLMClient
    web_origin: str
    admins_only: bool = True


@dataclass(frozen=True)
class Person:
    id: UUID
    first_name: str


class NotFound(Exception):
    """The job isn't in this user's inbox."""


class State(TypedDict, total=False):
    user_id: str
    job_id: str
    round: int
    people: list[dict[str, str]]  # id, first_name
    job: JobRow
    sender: drafts.Sender
    link: str
    staff: bool
    use_llm: bool
    text: str
    source: str
    model: str
    drafts: list[dict[str, Any]]


def build(deps: Deps) -> StateGraph[State]:
    async def load(state: State) -> State:
        user_id, job_id = UUID(state["user_id"]), UUID(state["job_id"])
        staff = await run_store.start_check(deps.db, user_id, job_id)
        job = await job_store.job_for_user(deps.db, job_id, user_id)
        if staff is None or job is None:
            raise NotFound
        return {
            "job": job,
            "staff": staff,
            "sender": await drafts.sender(deps.db, user_id, job_id),
            "link": await people.share_link(deps.db, user_id, job_id, deps.web_origin),
        }

    def decide(state: State) -> State:
        return {"use_llm": not deps.admins_only or bool(state.get("staff"))}

    def route(state: State) -> Literal["draft", "template"]:
        return "draft" if state.get("use_llm") else "template"

    def _template(state: State) -> str:
        return templates.effective(state["sender"].templates)["followup"]

    def _sample(state: State) -> dict[str, str]:
        return followup.given_for(state["sender"], state["job"], state["link"], "there")

    async def draft(state: State) -> State:
        written = await followup.write(
            deps.llm,
            state["job"],
            state["round"],
            use_llm=True,
            template=_template(state),
            sample=_sample(state),
        )
        return {"text": written.text, "source": written.source, "model": written.model}

    def template(state: State) -> State:
        return {"text": _template(state), "source": followup.TEMPLATE, "model": ""}

    def fill(state: State) -> State:
        out = []
        for person in state["people"]:
            name = people.safe_first_name(person.get("first_name", ""))
            given = followup.given_for(state["sender"], state["job"], state["link"], name)
            body = followup.fill(state["text"], given)
            out.append({"id": person["id"], "body": body, "word_count": templates.words(body)})
        return {"drafts": out}

    graph = StateGraph(State)
    graph.add_node("load", load)
    graph.add_node("decide", decide)
    graph.add_node("draft", draft)
    graph.add_node("template", template)
    graph.add_node("fill", fill)
    graph.add_edge(START, "load")
    graph.add_edge("load", "decide")
    graph.add_conditional_edges("decide", route)
    graph.add_edge("draft", "fill")
    graph.add_edge("template", "fill")
    graph.add_edge("fill", END)
    return graph


async def run(
    deps: Deps, user_id: UUID, job_id: UUID, round_: int, people_: list[Person]
) -> dict[str, Any]:
    """{"drafts": [{"id", "body", "word_count"}], "source": "ai" | "template", "model"}.
    Raises NotFound if the job isn't the user's."""
    graph = build(deps).compile()
    state: State = {
        "user_id": str(user_id),
        "job_id": str(job_id),
        "round": round_,
        "people": [{"id": str(p.id), "first_name": p.first_name} for p in people_],
    }
    final = await graph.ainvoke(state)
    return {
        "drafts": final.get("drafts") or [],
        "source": final.get("source") or followup.TEMPLATE,
        "model": final.get("model") or "",
    }
