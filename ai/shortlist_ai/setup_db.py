# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""LangGraph checkpoint tables (spec 3.6 Runtime, 10): `python -m shortlist_ai.setup_db`.

Runs from the Vercel build hook (pyproject.toml → [tool.vercel.scripts] build), never on
a cold start. It uses DATABASE_URL_MIGRATIONS, the session pooler: `setup()` creates
indexes CONCURRENTLY, which needs a session. Safe to run again: LangGraph records which
of its migrations ran.

`--check` then writes, reads and deletes one checkpoint through DATABASE_URL (the
transaction pooler) with the runtime's connection settings, to prove they work there.

Connection settings: LangGraph's own helper connects with prepare_threshold=0, which in
psycopg means "prepare every statement". Supabase's transaction pooler can't keep
prepared statements, so the runtime pool uses prepare_threshold=None (never prepare)
and the saver is given that pool (db.py).
"""

import argparse
import asyncio
import sys
import uuid
from typing import Any, TypedDict
from urllib.parse import urlsplit

from psycopg import AsyncConnection

from .db import Database, connect_kwargs
from .settings import get_settings

CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)

# Spec 7: Supabase's API roles get no access to these tables either (no-op elsewhere).
REVOKE_CHECKPOINT_TABLES = """
DO $$
DECLARE role_name text;
BEGIN
  FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
      EXECUTE format(
        'REVOKE ALL ON checkpoints, checkpoint_blobs, checkpoint_writes, '
        'checkpoint_migrations FROM %I', role_name);
    END IF;
  END LOOP;
END $$;
"""


async def setup(url: str, sslmode: str | None) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with await AsyncConnection.connect(url, **connect_kwargs(sslmode)) as conn:
        await AsyncPostgresSaver(conn).setup()
        await conn.execute(REVOKE_CHECKPOINT_TABLES)


class _CheckState(TypedDict, total=False):
    ok: bool


async def check(url: str, sslmode: str | None) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.graph import END, START, StateGraph

    async def mark(_: _CheckState) -> _CheckState:
        return {"ok": True}

    db = Database(url, sslmode=sslmode, max_size=2)
    try:
        saver = AsyncPostgresSaver(await db.pool())
        graph: Any = StateGraph(_CheckState)
        graph.add_node("mark", mark)
        graph.add_edge(START, "mark")
        graph.add_edge("mark", END)
        app = graph.compile(checkpointer=saver)
        thread = f"setup-check-{uuid.uuid4()}"
        config: Any = {"configurable": {"thread_id": thread}}
        await app.ainvoke({"ok": False}, config)
        state = await app.aget_state(config)
        await saver.adelete_thread(thread)
        if not state.values.get("ok"):
            sys.exit("Checkpoint round trip failed: the saved state didn't come back.")
    finally:
        await db.close()


def _host(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.hostname}:{parts.port}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="also round-trip a checkpoint via DATABASE_URL"
    )
    args = parser.parse_args()
    settings = get_settings()
    if settings.database_url_migrations is None:
        sys.exit(
            "DATABASE_URL_MIGRATIONS is not set. Add it in Vercel → Settings → "
            "Environment Variables (Supabase session pooler, port 5432)."
        )
    url = settings.database_url_migrations.get_secret_value()
    # psycopg's async mode can't use Windows' default Proactor loop; Selector works everywhere.
    asyncio.run(setup(url, settings.database_sslmode), loop_factory=asyncio.SelectorEventLoop)
    print(f"Checkpoint tables ready ({_host(url)}).", flush=True)
    if args.check:
        if settings.database_url is None:
            sys.exit("--check needs DATABASE_URL (the transaction pooler, port 6543).")
        runtime = settings.database_url.get_secret_value()
        asyncio.run(
            check(runtime, settings.database_sslmode), loop_factory=asyncio.SelectorEventLoop
        )
        print(f"Checkpoint round trip works through {_host(runtime)}.", flush=True)


if __name__ == "__main__":
    main()
