# 12. Docker exists, but only CI runs it

- **Status:** accepted, Block 13 (2026-12-07)

## Context

Production runs on Vercel, not containers, and the main developer's laptop has no Docker. Containers are still useful as a reproducible, documented way to run the whole system, and to test both services together.

## Decision

- Local development uses Python 3.13 and `uv` against the dev Supabase project.
- Each service has a multi-stage `python:3.13-slim` Dockerfile built from its lockfile, non-root, with a health check. A `serve` dependency group, installed only in the images, adds gunicorn and WhiteNoise (web) or uvicorn (ai); ai's dev group also has uvicorn for local runs.
- `docker.yml` builds both images and runs `docker-compose.yml` (web, ai, Postgres with pgvector, S3Mock) with fake LLM replies, then a smoke test: the demo, one whole fake application ending in a PDF read back from storage, and warm page timings.

## Consequences

- Every PR proves the two services work together over HTTP, which unit tests can't.
- The images aren't deployed anywhere, so they're kept honest only by that test.

## Alternatives considered

- **Docker for local development too:** not available on the laptop, and uv is fast enough.
- **No containers at all:** we'd lose the cross-service smoke test.
