# 6. Background work: Django Tasks with a QStash backend

- **Status:** accepted, Block 8 (2026-12-07)

## Context

Follow-ups, the nightly clean-up and EarlyBird's consumer must run on a schedule or in the background, with no request in flight. On Vercel there's nothing between requests: no always-on worker on the free plans.

## Decision

- Code uses Django 6.1's **Tasks framework** (`@task`, `.enqueue()`) for those three.
- Background runs (EarlyBird auto-prepare) don't need a task row: web publishes them through QStash straight to the AI service's signed `/internal/runs/{id}/execute`. Evidence embedding runs inside a request from the confirm flow's done page.
- A custom backend stores each task as a `task_results` row and, **after the transaction commits**, publishes only its id to Upstash QStash.
- QStash calls a signed internal endpoint, which runs the row once (idempotent on the row's state). Signatures are verified with the current and next signing keys.
- Schedules (follow-ups, clean-up, the EarlyBird tick) are QStash crons in IST, created idempotently by `manage.py setup_schedules`.
- Locally and in tests, `TASKS_BACKEND=immediate` runs tasks inline.

## Consequences

- Task arguments never leave our database; QStash sees only ids.
- Every delivery and retry counts against the daily budget, so the budget is counted in the database, not guessed.

## Alternatives considered

- **Vercel Cron alone:** fine for schedules, but it can't enqueue one-off work.
- **Celery or RQ with Redis:** needs a worker process that free hosting doesn't provide.
