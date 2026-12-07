# 2. The agent is a LangGraph graph with Postgres checkpoints

- **Status:** accepted, Block 3 (2026-12-06)

## Context

Preparing an application takes several LLM steps (parse, retrieve, fit check, draft, verify, critic, messages) and must **stop for the user** twice: when a deal-breaker blocks, and to review the drafted resume. On serverless, nothing stays in memory between requests, and a review can take minutes or days.

## Decision

- The run is a LangGraph `StateGraph` checkpointed by `langgraph-checkpoint-postgres` (`AsyncPostgresSaver`) with `thread_id = run_id`.
- Stops use `interrupt()`. Resuming is a new request (`POST /v1/runs/{id}/resume`) that rebuilds the graph and continues from the checkpoint, possibly in a different function instance.
- Each request runs one **segment** (to the next stop or the end) under a timeout well inside Vercel's 300 s limit. A failed segment can be retried from its last checkpoint.
- Connections go through Supabase's transaction pooler with prepared statements off (`prepare_threshold=None`). `python -m shortlist_ai.setup_db --check` round-trips a checkpoint through the pooler to prove it; that check on Supabase is still to be recorded (runbook §4). `setup()` runs from the deploy step (`python -m shortlist_ai.setup_db`), never on a cold start.
- Progress is written to `run_events` as it happens (the browser's fallback), and checkpoints of finished runs are deleted after 7 days.

## Consequences

- Pausing for a human is a first-class part of the graph, not a polling loop.
- One active run per user is enforced by a partial unique index, not by locks in memory.
- Checkpoints can grow; the nightly clean-up keeps them bounded.

## Alternatives considered

- **A hand-written state machine in the database:** fewer dependencies, but we'd rebuild interrupts, retries and state serialisation ourselves.
- **A long-running worker (Celery, a queue):** needs an always-on server, which the free plans don't give.
