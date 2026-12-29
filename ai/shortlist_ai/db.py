# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Postgres access for the AI service (spec 3.1, 3.17): psycopg 3, async, plain SQL.

Django owns the schema; every statement this service runs lives in `sql.py`, and a
CI contract test runs each one against web's migrated schema.

Supabase's transaction pooler (port 6543) may hand each transaction to a different
server connection, so prepared statements are off (prepare_threshold=None).
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

Conn = AsyncConnection[DictRow]
IDLE_S = 60  # a connection unused this long is closed


def connect_kwargs(sslmode: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "autocommit": True,
        "prepare_threshold": None,
        "row_factory": dict_row,
        "connect_timeout": 10,
    }
    if sslmode:
        kwargs["sslmode"] = sslmode
    return kwargs


class Database:
    """A small pool, opened on first use. Serverless instances are short-lived and
    concurrent runs per instance are few, so the pool stays small (Supavisor
    multiplexes the real server connections)."""

    def __init__(self, url: str, *, sslmode: str | None = None, max_size: int = 5) -> None:
        self._pool = AsyncConnectionPool(
            url,
            min_size=0,
            max_size=max_size,
            kwargs=connect_kwargs(sslmode),
            open=False,
            timeout=15,
            max_idle=IDLE_S,
        )
        self._lock = asyncio.Lock()
        self._opened = False
        self._used = time.time()  # the wall clock: a frozen function's other one may stop

    async def pool(self) -> AsyncConnectionPool[Conn]:
        """The opened pool, for libraries that take one (LangGraph's checkpointer)."""
        if not self._opened:
            async with self._lock:
                if not self._opened:
                    await self._pool.open()
                    self._opened = True
        # The pool closes idle connections itself, but not while the function is frozen
        # between requests: the server drops them then, and each one failed the first
        # query it was given afterwards (up to five requests in a row, 2026-12-29).
        idle, self._used = time.time() - self._used, time.time()
        if idle > IDLE_S:
            await self._pool.drain()
        # Rows are dicts (connect_kwargs sets row_factory); the pool's type can't say so.
        return cast("AsyncConnectionPool[Conn]", self._pool)

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Conn]:
        pool = await self.pool()
        async with pool.connection() as conn:
            yield conn
        self._used = time.time()

    async def close(self) -> None:
        if self._opened:
            await self._pool.close()
            self._opened = False


def vector_literal(values: list[float]) -> str:
    """pgvector's text format; the SQL casts it with ::vector (no numpy needed)."""
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"
