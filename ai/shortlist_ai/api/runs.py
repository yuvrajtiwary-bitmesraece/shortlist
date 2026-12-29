# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Interactive runs (spec 3.6): the browser calls these with its user token.

POST /v1/runs starts a run and streams Server-Sent Events until the first interrupt or
the end. POST /v1/runs/{id}/resume answers an interrupt, or retries a failed run from
its last checkpoint, and streams again. Errors before the stream starts are JSON with
a user-safe `detail`: 403 (no free runs left, or the saved key stopped working) and 429
(today's budget is used up, or too many runs at once) come with the way out in words.
"""

import contextlib
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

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


class SegmentResponse(StreamingResponse):
    """A run's stream. The request lasts until the segment is done, even if the browser
    leaves: a serverless function may freeze as soon as its request ends. (Starlette
    skips a background task when the server reports the browser's leaving as an error.)"""

    def __init__(self, stream: AsyncIterator[str], run_id: UUID) -> None:
        super().__init__(stream, media_type="text/event-stream", headers=SSE_HEADERS)
        self._run_id = run_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with contextlib.suppress(ClientDisconnect):
            await super().__call__(scope, receive, send)
        await runner.segment_over(self._run_id)


def _stream(
    deps: Deps, settings: Settings, run_id: UUID, graph_input: object, initial: dict[str, Any]
) -> StreamingResponse:
    segment = runner.stream_segment(deps, settings, run_id, graph_input, initial)
    return SegmentResponse(segment, run_id)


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
    app = runner.AppClients(llm, embedder)
    try:
        started = await runner.create_run(db, settings, user_id, body.job_id, app)
    except runner.RunRejected as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    payer = started.payer
    initial = runner.initial_state(started.run_id, user_id, body.job_id, payer.billing)
    deps = Deps(db, runner.CountingLLM(payer.llm), payer.embedder, storage, settings)
    return _stream(deps, settings, started.run_id, initial, initial)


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
    app = runner.AppClients(llm, embedder)
    try:
        graph_input, initial, payer = await runner.prepare_resume(
            db, settings, run_id, UUID(user.subject), body.decision, app, review
        )
    except runner.RunRejected as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    deps = Deps(db, runner.CountingLLM(payer.llm), payer.embedder, storage, settings)
    return _stream(deps, settings, run_id, graph_input, initial)
