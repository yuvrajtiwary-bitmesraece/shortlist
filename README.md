# Shortlist

Shortlist turns a job post into an honest, tailored application in minutes (fit check, one-page resume, people to ask for a referral, messages and an email ready to send), then tracks what happens so you learn what gets you callbacks.

> **Status:** under construction. Done: Google sign-in, both service skeletons, CI (Block 1); resume upload, contact masking, evidence, embeddings and hybrid search, GitHub import (Block 2). Next: jobs and the fit check (Block 3). See [docs/shortlist-spec.md](docs/shortlist-spec.md) for the full spec and [docs/interview-notes.md](docs/interview-notes.md) for build notes.

## Repository layout

| Folder | What it is |
|---|---|
| `web/` | Django 6.1 site: pages, sign-in, profiles, jobs, tracker (Vercel project 1) |
| `ai/` | FastAPI service: every LLM call, the LangGraph agent, PDF rendering (Vercel project 2) |
| `docs/` | Spec, runbook, spec deltas, interview notes |

```mermaid
flowchart LR
  B[Browser] -->|HTML + HTMX, session cookie| W[web: Django]
  B -->|Bearer JWT, 10 min| A[ai: FastAPI]
  W -->|POST /ai/token mints the JWT| B
  W -->|service JWT, 2 min| A
  W --> DB[(Supabase Postgres + pgvector, Mumbai)]
  A --> DB
  A -->|masked text only| G[Gemini API]
  W -->|public data, read-only token| GH[GitHub GraphQL]
```

**How a resume becomes evidence:** the PDF is read in the web service, and the name, emails, phones and links become `[NAME]`, `[EMAIL]`, `[PHONE]`, `[URL_n]`. Only that masked text goes to the AI service, which extracts structured data with Gemini and flags any bullet that isn't word for word. The user confirms on an editable screen, and each bullet, skills line, achievement and education entry becomes an evidence item. Each item has a generated `tsvector` and a 768-dimension embedding. Search combines the vector top 20 and the full-text top 20 with reciprocal rank fusion.

## Local development (no Docker)

Prerequisites: Python 3.13 and [`uv`](https://docs.astral.sh/uv/). First-time account setup (Google Cloud, AI Studio, Supabase, GitHub, Vercel) is in [docs/runbook.md](docs/runbook.md).

```sh
uv python install 3.13
cp web/.env.example web/.env   # then fill in the dev values (runbook section 1)
cp ai/.env.example ai/.env
```

**web** (http://localhost:8000):

```sh
cd web
uv sync
uv run python manage.py migrate     # uses DATABASE_URL_MIGRATIONS (session pooler)
uv run python manage.py runserver
uv run python scripts/tailwind.py watch   # second terminal, while editing templates
uv run python manage.py search_evidence --email you@example.com "Django REST APIs"   # try the hybrid search
```

`manage.py` commands need a reachable database: Django's checks for generated columns ask Postgres for its version. Add `--skip-checks` to `makemigrations` when offline.

**ai** (http://localhost:8001, API docs at /docs locally only):

```sh
cd ai
uv sync
uv run uvicorn shortlist_ai.app:app --port 8001 --reload
```

With `LLM_MODE=fake` (the default) the AI service answers with a fixed, fictional profile, so the pages work without a Gemini key.

## Tests and CI

```sh
uv run pytest -m "not integration"   # in web/ or ai/: unit tests, no database needed
uv run ruff format --check . && uv run ruff check . && uv run mypy .
uvx pre-commit install               # once: format and lint on every commit
```

Tests that touch the database are marked `integration` automatically and run in CI against Postgres (`pgvector/pgvector:pg17`). [`ci.yml`](.github/workflows/ci.yml) runs, for each service, format → lint → types → unit tests → integration tests → migration check → CSS check → `pip-audit`. The `ai` job first migrates web's schema into its Postgres, then runs every SQL statement of the AI service against it (contract test) and the hybrid search tests.

## Performance (measured)

| Date | What | Result |
|---|---|---|
| 2026-12-06 | Landing page, local, anonymous | 0 database queries, 1.3 ms server time |
| 2026-12-06 | Landing page weight | 18.5 KB CSS + 52 KB HTMX (uncompressed), under the 150 KB budget |
| 2026-12-06 | Hybrid search plan (CI Postgres, a few rows per user) | Both top-20 lists use the `user_id` index, then an exact sort (vector distance; `ts_rank_cd`). The join back for the text hash-joins the whole 40-row test table, Postgres's choice at that size. HNSW is picked only when one user has many items. Re-check the plan, with `EXPLAIN ANALYZE` timings, on Supabase once real data exists |

## License

MIT
