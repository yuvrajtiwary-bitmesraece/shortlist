# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""FastAPI dependencies for the shared clients the app keeps on `app.state`.

Tests swap them by assigning `app.state.llm`, `app.state.embedder`, `app.state.db` or
`app.state.storage`.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from .db import Database
from .embed.embedder import Embedder
from .llm import LLMClient
from .storage import Storage


def _db(request: Request) -> Database:
    db: Database | None = request.app.state.db
    if db is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Database is not configured.")
    return db


def _llm(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


def _embedder(request: Request) -> Embedder:
    embedder: Embedder = request.app.state.embedder
    return embedder


def _storage(request: Request) -> Storage:
    storage: Storage = request.app.state.storage
    return storage


DB = Annotated[Database, Depends(_db)]
LLM = Annotated[LLMClient, Depends(_llm)]
EmbedderDep = Annotated[Embedder, Depends(_embedder)]
StorageDep = Annotated[Storage, Depends(_storage)]
