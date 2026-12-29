# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The application agent (spec 3.6):

    load_context → parse_job (only if not parsed yet) → retrieve_evidence → fit_check
    → knockout_gate → draft_resume → verify_claims → critic
      ↺ back to draft_resume with feedback (at most 2 redrafts)
    → prepare_review → human_review ⇄ apply_review (until edits are confirmed)
    → render_pdf → draft_outreach → finalize → END

A "No" at the knockout gate ends the run there. So does a user who isn't allowed to
tailor yet (TAILORING_ADMINS_ONLY, until trials arrive in Block 9). State holds only
plain JSON values (dicts, lists, strings), so checkpoints stay readable and portable.

Nodes report progress through LangGraph's stream writer; the runner stores every event
in run_events and forwards it to the browser. Code before `interrupt()` runs again when
the run resumes, so the interrupting nodes do nothing there but compute and ask; their
side effects live in the nodes before and after them.
"""

import asyncio
import hashlib
import logging
import secrets
from dataclasses import asdict
from typing import Any, Literal, TypedDict, cast
from uuid import UUID

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from uuid_utils.compat import uuid7

from ... import crypto
from ...embed.search import search
from ...embed.store import catch_up
from ...jobs import store as job_store
from ...jobs.knockouts import Knockout, ProfileFacts, knockouts, question
from ...jobs.schema import ParsedJob
from ...outreach import drafts as outreach_drafts
from ...outreach.why_me import Line, why_me_line
from ...pdf import renderer
from ...resumes import store as resume_store
from ...resumes.content import iter_bullets
from ...runs import store as run_store
from ...storage import StorageError
from ...verify.critic import critique
from . import claims, draft, review
from .deps import Deps, RunFailure
from .fit import Requirement, fit_check, requirements_from, resolve, score

logger = logging.getLogger(__name__)

EVIDENCE_PER_REQUIREMENT = 3
MAX_DRAFTS = 3  # the first draft and at most 2 redrafts (spec 3.6 node 9)
# A redraft runs only while drafts get better: one that fixed nothing is the model's
# answer to that feedback, and asking again costs a draft and a check for the same.
READY = "Your tailored resume and messages are ready."
BY_WORDS = (
    "Gemini couldn't help with the search this time, so we matched your lines by their "
    "words. A line that says the same thing in other words may be missed."
)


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
    billing: str  # "owner" (ADMIN_EMAILS), "trial" or "own_key"
    material: dict[str, Any]  # entries and evidence with short ids (resumes/store.py)
    content: dict[str, Any]  # the current draft (resumes/content.py)
    verification: dict[str, Any]
    critic: dict[str, Any]
    iteration: int  # drafts so far
    feedback: list[str]  # what the next redraft must fix
    fixable: int  # problems in the current draft another draft could fix
    fixable_before: int | None  # the same, for the draft before it
    draft_before: dict[str, Any]  # that draft, its verification and critic: a worse one goes
    resume_version_id: str
    review: dict[str, Any]  # the user's last review answer (ReviewInput)
    review_warnings: dict[str, list[str]]  # unproven edits awaiting confirmation
    approved: bool
    final_content: dict[str, Any]
    pdf: dict[str, Any]  # path, pages, dropped, share_token
    why_me: dict[str, Any]  # text, evidence_ids, left_out: asked for while the PDF is made
    outreach: list[dict[str, Any]]  # outreach_drafts rows, written by finalize
    done_message: str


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
        user_id = UUID(state["user_id"])
        await catch_up(deps.db, deps.embedder, user_id)
        # One embedding call for every requirement, then one search each, in parallel.
        results = await search(
            deps.db,
            deps.embedder,
            user_id,
            [r.query() for r in reqs],
            top=EVIDENCE_PER_REQUIREMENT,
            by_words=lambda: emit("warning", "retrieve_evidence", BY_WORDS),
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

    def after_gate(state: RunState) -> Literal["draft_resume", "__end__"]:
        if state.get("decision") != "yes":
            return "__end__"
        return "draft_resume"

    async def draft_resume(state: RunState) -> RunState:
        iteration = int(state.get("iteration") or 0) + 1
        emit(
            "step_started",
            "draft_resume",
            "Writing your tailored resume…"
            if iteration == 1
            else "Rewriting the lines that didn't pass the checks…",
        )
        material = state.get("material") or await resume_store.material(
            deps.db, UUID(state["user_id"])
        )
        if not any(entry["bullets"] for entry in material["entries"]):
            raise RunFailure("Your profile has no job or project lines to build a resume from.")
        generation = await draft.draft(
            deps.llm, state["job"], state["fit"]["requirements"], material,
            state.get("feedback") or [],
        )  # fmt: skip
        content = draft.resolve(generation.value, material)
        if not any(True for _ in iter_bullets(content)):
            content = draft.original_content(material)  # nothing usable: start from originals
        bullets = [b for _, _, b in iter_bullets(content)]
        edited = sum(1 for b in bullets if b["change"] != "none")
        emit(
            "step_finished",
            "draft_resume",
            f"Picked {len(bullets)} lines for this job; reworded {edited}.",
        )
        return {"material": material, "content": content, "iteration": iteration}

    async def verify_claims(state: RunState) -> RunState:
        emit("step_started", "verify_claims", "Checking every line against your evidence…")
        verification, _ = await claims.verify(deps.llm, state["content"], state["material"])
        flagged = sum(1 for f in verification["bullets"].values() if f["problems"])
        emit(
            "step_finished",
            "verify_claims",
            "Every line is backed by your evidence."
            if not flagged
            else f"{flagged} line(s) say something the evidence doesn't.",
        )
        return {"verification": verification}

    async def run_critic(state: RunState) -> RunState:
        skills = {r["id"]: r.get("skills") or [] for r in state.get("requirements") or []}
        proven = [
            {**row, "skills": skills.get(row["id"], [])}
            for row in state["fit"]["requirements"]
            if row["kind"] == "must" and row["status"] == "proven"
        ]
        material = state["material"]
        bullet_ids = {
            e["id"] for e in material["evidence"]
            if any(e["short"] in entry["bullets"] for entry in material["entries"])
        }  # fmt: skip
        found = critique(state["content"], proven, bullet_ids)
        if proven:
            covered = found["proven_musts"] - len(found["missing"])
            emit(
                "progress",
                "critic",
                f"The resume covers {covered} of {found['proven_musts']} proven must-haves.",
            )
        feedback = draft.feedback_lines(state["content"], state["verification"], found, material)
        fixable = draft.redraft_count(state["content"], state["verification"], found)
        last, before = state.get("fixable"), state.get("draft_before")
        update: RunState = {
            "critic": found,
            "feedback": feedback,
            "fixable": fixable,
            "fixable_before": last,
        }
        if before and last is not None and fixable > last:
            # The rewrite has more wrong with it than the draft it was to improve: the
            # user reviews that one (after_critic stops here).
            emit("progress", "critic", "The first wording was better, so we kept it.")
            return {**update, **cast("RunState", before)}
        kept = {
            "content": state["content"],
            "verification": state["verification"],
            "critic": found,
        }
        return {**update, "draft_before": kept}

    def after_critic(state: RunState) -> Literal["draft_resume", "prepare_review"]:
        fixable = int(state.get("fixable") or 0)
        before = state.get("fixable_before")
        better = before is None or fixable < before
        if fixable and better and int(state.get("iteration") or 0) < MAX_DRAFTS:
            return "draft_resume"
        return "prepare_review"  # review.settle repairs what's left

    async def prepare_review(state: RunState) -> RunState:
        content = review.settle(state["content"], state["verification"], state["critic"])
        saved = await resume_store.save_draft(
            deps.db,
            version_id=UUID(state.get("resume_version_id") or str(uuid7())),
            user_id=UUID(state["user_id"]),
            job_id=UUID(state["job_id"]),
            run_id=UUID(state["run_id"]),
            content=content,
            verification=state["verification"],
            critic=state["critic"],
        )
        if saved is None:
            raise RunFailure("This resume was already approved.")
        emit("step_finished", "prepare_review", "Your tailored resume is ready to review.")
        return {"content": content, "resume_version_id": str(saved)}

    async def human_review(state: RunState) -> RunState:
        warnings = state.get("review_warnings") or {}
        answer = interrupt(
            {
                "kind": "review",
                "step": "human_review",
                "question": (
                    "Some of your edits aren't in your sources. Keep them anyway?"
                    if warnings
                    else "Check each line, then approve your resume."
                ),
                "resume_version_id": state["resume_version_id"],
                "warnings": warnings,
                "decisions": (state.get("review") or {}).get("decisions") or {},
            }
        )
        return {"review": answer if isinstance(answer, dict) else {}}

    async def apply_review(state: RunState) -> RunState:
        answer = review.ReviewInput.model_validate(state.get("review") or {})
        texts = {e["id"]: e["text"] for e in state["material"]["evidence"]}
        final, unproven = review.apply_decisions(state["content"], answer, texts)
        warned = state.get("review_warnings") or {}
        # "Keep them anyway" covers what the user was shown, not a new edit beside it.
        news = any(warned.get(bullet) != problems for bullet, problems in unproven.items())
        if unproven and (news or not answer.confirm_unproven):
            emit(
                "progress",
                "human_review",
                f"{len(unproven)} edit(s) name something your evidence doesn't. Check them.",
            )
            return {"review_warnings": unproven, "approved": False}
        emit("progress", "human_review", "You approved your resume.")
        return {"final_content": final, "review_warnings": {}, "approved": True}

    def after_review(state: RunState) -> Literal["human_review", "render_pdf"]:
        return "render_pdf" if state.get("approved") else "human_review"

    async def ask_why_me(state: RunState) -> dict[str, Any]:
        line = await why_me_line(
            deps.llm, state["job"], state["fit"]["requirements"], state.get("evidence") or {}
        )
        return {
            "text": line.text,
            "evidence_ids": list(line.evidence_ids),
            "left_out": line.left_out,
        }

    async def render_pdf(state: RunState) -> RunState:
        # The "why me" line needs the fit report, not the PDF: ask for it while the PDF
        # is made, so an approval waits for the slower of the two instead of both.
        asked = asyncio.create_task(ask_why_me(state))
        try:
            made = await make_pdf(state)
        except BaseException:
            asked.cancel()
            raise
        try:
            return {**made, "why_me": await asked}
        except Exception:  # never undo an approved PDF: the messages step asks again
            logger.warning("why_me line beside the PDF failed", exc_info=True)
            return made

    async def make_pdf(state: RunState) -> RunState:
        emit("step_started", "render_pdf", "Making your one-page PDF…")
        user_id = UUID(state["user_id"])
        upload_id = (state.get("material") or {}).get("upload_id")
        header = await resume_store.header(deps.db, user_id, upload_id)
        phone = crypto.decrypt(deps.settings, header.phone_enc) if deps.settings else ""
        rendered = await asyncio.to_thread(renderer.render, state["final_content"], header, phone)
        parsed = state.get("parsed") or {}
        job = state["job"]
        name = renderer.file_name(
            header.name,
            job.get("company") or parsed.get("company") or "",
            job.get("title") or parsed.get("title") or "",
        )
        key = f"{user_id}/{state['resume_version_id']}/{name}"
        try:
            await deps.storage.put(key, rendered.pdf, "application/pdf")
        except StorageError as exc:
            raise RunFailure(exc.message) from exc
        approved = await resume_store.approve(
            deps.db,
            run_id=UUID(state["run_id"]),
            content=rendered.content,
            pdf_path=key,
            pdf_sha256=hashlib.sha256(rendered.pdf).hexdigest(),
            pages=rendered.pages,
            share_token=secrets.token_urlsafe(16),  # 22 characters
        )
        if approved is None:
            raise RunFailure("We couldn't find the draft for this run. Start a new check.")
        if rendered.pages > 1:
            message = f"Your PDF is ready, but it runs to {rendered.pages} pages."
        elif rendered.dropped:
            message = f"Your one-page PDF is ready ({rendered.dropped} lines left out to fit)."
        else:
            message = "Your one-page PDF is ready."
        emit("step_finished", "render_pdf", message, {"pages": rendered.pages})
        return {
            "pdf": {
                "path": key,
                "pages": rendered.pages,
                "dropped": rendered.dropped,
                "share_token": approved[1],
            }
        }

    async def draft_outreach(state: RunState) -> RunState:
        emit("step_started", "draft_outreach", "Writing your messages…")
        who = await outreach_drafts.sender(deps.db, UUID(state["user_id"]), UUID(state["job_id"]))
        asked = state.get("why_me")
        if asked is None:  # a run whose PDF was made before the line was asked alongside
            asked = await ask_why_me(state)
        line = Line(asked["text"], tuple(asked["evidence_ids"]), asked["left_out"])
        if line.left_out:
            emit("warning", "draft_outreach", line.left_out)
        rows = outreach_drafts.compose(
            who,
            state["job"],
            state.get("parsed") or {},
            outreach_drafts.resume_link(deps.web_origin, state["pdf"].get("share_token") or ""),
            line,
        )
        emit(
            "step_finished",
            "draft_outreach",
            "Your connection note, referral request and cold email are ready.",
        )
        return {"outreach": rows}

    async def finalize(state: RunState) -> RunState:
        user_id, job_id = UUID(state["user_id"]), UUID(state["job_id"])
        await outreach_drafts.replace(
            deps.db,
            run_id=UUID(state["run_id"]),
            user_id=user_id,
            job_id=job_id,
            drafts=state.get("outreach") or [],
        )
        await resume_store.mark_prepared(deps.db, user_id, job_id)
        return {"done_message": READY}

    graph = StateGraph(RunState)
    graph.add_node("load_context", load_context)
    graph.add_node("parse_job", parse_job)
    graph.add_node("retrieve_evidence", retrieve_evidence)
    graph.add_node("fit_check", check_fit)
    graph.add_node("knockout_gate", knockout_gate)
    graph.add_node("draft_resume", draft_resume)
    graph.add_node("verify_claims", verify_claims)
    graph.add_node("critic", run_critic)
    graph.add_node("prepare_review", prepare_review)
    graph.add_node("human_review", human_review)
    graph.add_node("apply_review", apply_review)
    graph.add_node("render_pdf", render_pdf)
    graph.add_node("draft_outreach", draft_outreach)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "load_context")
    graph.add_conditional_edges("load_context", after_load)
    graph.add_edge("parse_job", "retrieve_evidence")
    graph.add_edge("retrieve_evidence", "fit_check")
    graph.add_edge("fit_check", "knockout_gate")
    graph.add_conditional_edges("knockout_gate", after_gate)
    graph.add_edge("draft_resume", "verify_claims")
    graph.add_edge("verify_claims", "critic")
    graph.add_conditional_edges("critic", after_critic)
    graph.add_edge("prepare_review", "human_review")
    graph.add_edge("human_review", "apply_review")
    graph.add_conditional_edges("apply_review", after_review)
    graph.add_edge("render_pdf", "draft_outreach")
    graph.add_edge("draft_outreach", "finalize")
    graph.add_edge("finalize", END)
    return graph
