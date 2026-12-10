# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Endpoints only QStash calls (spec 3.13). Each request must carry a valid
`Upstash-Signature` for this exact URL and body; anything else gets 401.

POST /internal/runs/{id}/execute runs a background run (EarlyBird auto-prepare) that
web created as `queued`, until its first stop. The reply is 200 whatever the run's
outcome, so QStash doesn't retry work that already happened: the run row and its
events say how it went, and web's callback reads them. Only an unexpected error (the
database unreachable) is a 5xx, which QStash retries; the retry finds the run already
claimed and does nothing.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import qstash_signed
from ..deps import DB, LLM, EmbedderDep, StorageDep
from ..runs import runner
from ..settings import Settings, get_settings

router = APIRouter(prefix="/internal/runs")


async def require_qstash(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> None:
    """Checked before anything else (the database included): 401 unless QStash signed
    this exact URL and body."""
    body = await request.body()
    signature = request.headers.get("Upstash-Signature", "")
    if not qstash_signed(settings, signature, body, request.url.path):
        raise HTTPException(401, "Unauthorized")


@router.post("/{run_id}/execute")
async def execute(
    run_id: UUID,
    _signed: Annotated[None, Depends(require_qstash)],
    db: DB,
    llm: LLM,
    embedder: EmbedderDep,
    storage: StorageDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    app = runner.AppClients(llm, embedder)
    status = await runner.run_in_background(db, settings, run_id, app, storage)
    return {"status": status}
