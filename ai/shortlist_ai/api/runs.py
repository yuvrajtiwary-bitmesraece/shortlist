"""Interactive runs (spec 3.6): the browser calls these with its user token.

POST /v1/runs starts a run and streams Server-Sent Events until the first interrupt or
the end. POST /v1/runs/{id}/resume answers an interrupt, or retries a failed run from
its last checkpoint, and streams again. Errors before the stream starts are JSON with
a user-safe `detail`.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth import UserPrincipal
from ..deps import DB, LLM, EmbedderDep, StorageDep
from ..graphs.application.deps import Deps
from ..graphs.application.review import ReviewInput
from ..runs import runner
from ..settings import Settings, get_settings

router = APIRouter(prefix="/v1/runs")

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


class StartRun(BaseModel):
    job_id: UUID


class ResumeRun(BaseModel):
    """The answer to the pending question: `decision` for a deal-breaker, `review` for
    the tailored resume. Neither: retry a failed run from its last checkpoint."""

    decision: Literal["yes", "no"] | None = None
    review: ReviewInput | None = None


def _stream(
    deps: Deps, settings: Settings, run_id: UUID, graph_input: object, initial: dict[str, Any]
) -> StreamingResponse:
    return StreamingResponse(
        runner.stream_segment(deps, settings, run_id, graph_input, initial),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("")
async def start(
    body: StartRun,
    user: UserPrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    storage: StorageDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> StreamingResponse:
    user_id = UUID(user.subject)
    try:
        run_id, billing = await runner.create_run(db, user_id, body.job_id)
    except runner.RunRejected as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    initial = runner.initial_state(run_id, user_id, body.job_id, billing)
    deps = Deps(db, runner.CountingLLM(llm), embedder, storage, settings)
    return _stream(deps, settings, run_id, initial, initial)


@router.post("/{run_id}/resume")
async def resume(
    run_id: UUID,
    body: ResumeRun,
    user: UserPrincipal,
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    storage: StorageDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> StreamingResponse:
    review = body.review.model_dump() if body.review is not None else None
    try:
        graph_input, initial = await runner.prepare_resume(
            db, run_id, UUID(user.subject), body.decision, review
        )
    except runner.RunRejected as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    deps = Deps(db, runner.CountingLLM(llm), embedder, storage, settings)
    return _stream(deps, settings, run_id, graph_input, initial)
