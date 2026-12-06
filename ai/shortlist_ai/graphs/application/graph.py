"""The application agent, part 1 (spec 3.6):

    load_context → parse_job (only if not parsed yet) → retrieve_evidence → fit_check
    → knockout_gate → END

Block 4 adds drafting, verification and review after the gate. State holds only plain
JSON values (dicts, lists, strings), so checkpoints stay readable and portable.

Nodes report progress through LangGraph's stream writer; the runner stores every event
in run_events and forwards it to the browser. Code before `interrupt()` runs again when
the run resumes, so the gate does nothing there but compute and ask.
"""

from dataclasses import asdict
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ...embed.search import search
from ...jobs import store as job_store
from ...jobs.knockouts import Knockout, ProfileFacts, knockouts, question
from ...jobs.schema import ParsedJob
from ...runs import store as run_store
from .deps import Deps, RunFailure
from .fit import Requirement, fit_check, requirements_from, resolve, score

EVIDENCE_PER_REQUIREMENT = 3


class RunState(TypedDict, total=False):
    run_id: str
    user_id: str
    job_id: str
    job: dict[str, Any]  # title, company, location, description
    parsed: dict[str, Any] | None
    profile: dict[str, Any]  # years_experience, city, degree, evidence_count
    requirements: list[dict[str, Any]]
    evidence: dict[str, list[dict[str, Any]]]  # requirement id → hits
    fit: dict[str, Any]
    knockouts: list[dict[str, Any]]
    decision: str  # the knockout gate's answer: "yes" or "no"


def emit(type_: str, step: str, message: str, data: dict[str, Any] | None = None) -> None:
    get_stream_writer()({"type": type_, "step": step, "message": message, "data": data or {}})


def _job_row(state: RunState) -> job_store.JobRow:
    job = state["job"]
    return job_store.JobRow(
        id=UUID(state["job_id"]),
        title=job.get("title", ""),
        company=job.get("company", ""),
        location=job.get("location", ""),
        description=job.get("description", ""),
        parsed=state.get("parsed"),
        parsed_model="",
    )


def build(deps: Deps) -> StateGraph[RunState]:
    async def load_context(state: RunState) -> RunState:
        emit("step_started", "load_context", "Reading the job and your profile…")
        job = await job_store.job_for_user(deps.db, UUID(state["job_id"]), UUID(state["user_id"]))
        if job is None:
            raise RunFailure("We couldn't find that job.")
        facts, evidence_count = await job_store.profile_facts(deps.db, UUID(state["user_id"]))
        if evidence_count == 0:
            raise RunFailure("Your profile has no evidence yet. Add your resume first.")
        emit(
            "step_finished",
            "load_context",
            f"Your profile has {evidence_count} evidence items to check against.",
        )
        return {
            "job": {
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "description": job.description,
            },
            "parsed": job.parsed,
            "profile": {**asdict(facts), "evidence_count": evidence_count},
        }

    def after_load(state: RunState) -> Literal["parse_job", "retrieve_evidence"]:
        return "parse_job" if state.get("parsed") is None else "retrieve_evidence"

    async def parse_job(state: RunState) -> RunState:
        emit("step_started", "parse_job", "Reading the job post…")
        parsed, _, _ = await job_store.ensure_parsed(deps.db, deps.llm, _job_row(state))
        emit(
            "step_finished",
            "parse_job",
            f"Found {len(parsed.must_have)} must-haves and "
            f"{len(parsed.nice_to_have)} nice-to-haves.",
        )
        return {"parsed": parsed.model_dump(mode="json")}

    async def retrieve_evidence(state: RunState) -> RunState:
        reqs = requirements_from(state.get("parsed") or {})
        if not reqs:
            raise RunFailure("We couldn't find any requirements in this job post.")
        emit(
            "step_started",
            "retrieve_evidence",
            f"Searching your evidence for {len(reqs)} requirements…",
        )
        # One embedding call for every requirement, then one search each, in parallel.
        results = await search(
            deps.db,
            deps.embedder,
            UUID(state["user_id"]),
            [r.query() for r in reqs],
            top=EVIDENCE_PER_REQUIREMENT,
        )
        evidence = {
            req.id: [
                {"id": str(h.id), "text": h.text, "source_ref": h.source_ref, "score": h.score}
                for h in hits
            ]
            for req, hits in zip(reqs, results, strict=True)
        }
        covered = sum(1 for hits in results if hits)
        emit(
            "step_finished",
            "retrieve_evidence",
            f"Found possible evidence for {covered} of {len(reqs)} requirements.",
        )
        return {
            "requirements": [{**asdict(r), "skills": list(r.skills)} for r in reqs],
            "evidence": evidence,
        }

    async def check_fit(state: RunState) -> RunState:
        emit("step_started", "fit_check", "Checking each requirement against your evidence…")
        reqs = [
            Requirement(r["id"], r["kind"], r["text"], tuple(r.get("skills") or []))
            for r in state["requirements"]
        ]
        generation, ids = await fit_check(deps.llm, state["job"], reqs, state["evidence"])
        rows = resolve(generation.value, reqs, ids)
        profile = state["profile"]
        facts = ProfileFacts(
            years_experience=float(profile.get("years_experience") or 0),
            city=profile.get("city") or "",
            degree=profile.get("degree") or "",
        )
        found = knockouts(ParsedJob.model_validate(state["parsed"]), facts)
        value = score(rows, found)
        summary = generation.value.summary.strip()[:1500]
        await run_store.save_fit_report(
            deps.db,
            UUID(state["run_id"]),
            score=value,
            requirements=rows,
            knockouts=[k.to_dict() for k in found],
            recommendation=generation.value.recommendation,
            summary=summary,
        )
        proven = sum(1 for r in rows if r["status"] == "proven")
        emit(
            "step_finished",
            "fit_check",
            f"Fit score {value}/100: {proven} of {len(rows)} requirements proven.",
            {"score": value},
        )
        return {
            "fit": {
                "score": value,
                "requirements": rows,
                "summary": summary,
                "recommendation": generation.value.recommendation,
            },
            "knockouts": [k.to_dict() for k in found],
        }

    async def knockout_gate(state: RunState) -> RunState:
        blocks = [Knockout(**k) for k in state.get("knockouts") or [] if k["severity"] == "block"]
        if not blocks:
            return {"decision": "yes"}
        answer = interrupt(
            {
                "kind": "knockout_confirm",
                "step": "knockout_gate",
                "question": question(blocks),
                "knockouts": [k.to_dict() for k in blocks],
            }
        )
        decision = "yes" if str(answer).strip().lower() == "yes" else "no"
        emit(
            "progress",
            "knockout_gate",
            "You chose to continue." if decision == "yes" else "You chose to stop here.",
        )
        return {"decision": decision}

    graph = StateGraph(RunState)
    graph.add_node("load_context", load_context)
    graph.add_node("parse_job", parse_job)
    graph.add_node("retrieve_evidence", retrieve_evidence)
    graph.add_node("fit_check", check_fit)
    graph.add_node("knockout_gate", knockout_gate)
    graph.add_edge(START, "load_context")
    graph.add_conditional_edges("load_context", after_load)
    graph.add_edge("parse_job", "retrieve_evidence")
    graph.add_edge("retrieve_evidence", "fit_check")
    graph.add_edge("fit_check", "knockout_gate")
    graph.add_edge("knockout_gate", END)
    return graph
