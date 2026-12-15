# Engineering notes

The README covers what Shortlist does and how it's put together. This page keeps the detail
behind it: the agent graph as text, the free-tier limits, the test and eval setup, observability
and measured numbers.

- [The agent graph](#the-agent-graph)
- [Why two services](#why-two-services)
- [Free tiers in detail](#free-tiers-in-detail)
- [How it connects to EarlyBird and AI Mock Interview](#how-it-connects)
- [Tests and CI](#tests-and-ci)
- [Demo, Docker and security scans](#demo-docker-and-security-scans)
- [Evals](#evals)
- [Observability](#observability)
- [Numbers, measured, with dates](#numbers-measured-with-dates)

## The agent graph

The application agent is a LangGraph graph whose state is saved in Postgres after every step, so a run can pause for you (a deal-breaker question, the review screen) and resume in a later request, even in a new serverless function.

```mermaid
flowchart TD
  start([start]) --> load[load_context]
  load -->|job not parsed yet| parse[parse_job]
  load -->|already parsed| retrieve[retrieve_evidence]
  parse --> retrieve
  retrieve -->|one hybrid search per requirement| fit[fit_check]
  fit --> gate{knockout_gate}
  gate -->|"deal-breaker: pauses and asks"| ask[/"you: continue?"/]
  ask -->|no| stop([end])
  ask -->|yes| draft
  gate -->|no deal-breaker| draft[draft_resume]
  draft --> verify[verify_claims]
  verify --> critic{critic}
  critic -->|"problems, at most 2 redrafts"| draft
  critic -->|"passes, or out of redrafts"| prepare[prepare_review]
  prepare --> review[/"human_review: pauses for you"/]
  review --> apply{apply_review}
  apply -->|"an edit names something unproven: ask again"| review
  apply -->|approved| render[render_pdf]
  render -->|"Typst, trimmed to one page"| outreach[draft_outreach]
  outreach --> finalize[finalize] --> done([end])
```

- **Model calls per run, from the code:** 1 fit check, 1–3 drafts, 0–3 claim checks (only when lines were reworded), 0–1 "why me" line, plus 1 job parse if the job wasn't parsed yet, and one embedding batch. So 2 to 9 model calls; measured numbers from production go in [Numbers](#numbers-measured-with-dates). The critic, the score, the number and tool checks, the one-page trimming and the message templates are plain code.
- Progress streams to the browser over SSE; if streaming fails, the page polls instead ([ADR 8](adr/0008-live-progress-sse-with-polling-fallback.md)).

## Why two services

The site is ordinary web work: sign-in, forms, lists, the admin, migrations, CSRF. Django does all of it well and keeps the pages server-rendered and light. The AI work is different: a stateful agent, long streamed responses, heavy libraries. FastAPI streams naturally, and keeping LangChain, typst and google-genai out of the web project keeps the site's functions small and fast to start. Both share one Postgres; Django owns every migration, and a CI contract test runs each of the AI service's SQL statements against web's schema ([ADR 1](adr/0001-two-services.md)).

## Free tiers in detail

No service here is paid, and billing is never turned on. Limits checked in December 2026 ([spec §2](shortlist-spec.md), [spec deltas](spec-deltas.md)).

| Service | Free limit that matters | How Shortlist copes |
|---|---|---|
| Vercel Hobby | 300 s per request, 4.5 MB bodies, one region, non-commercial use, 100 deployments a day | Two projects in Mumbai; only the project whose folder changed deploys; 3 daily Vercel Cron jobs; the web project has no AI libraries; each agent segment has a 150 s limit, and a retry resumes from its checkpoint; resumes ≤ 3 MB |
| Supabase Free | 500 MB database, 1 GB storage, pauses after a week idle, no backups | A nightly task applies retention rules and keeps the project active; the transaction pooler for requests; manual `pg_dump` backups (runbook §15) |
| Gemini API free tier | Per-project daily and per-minute limits (shown in AI Studio), reset at midnight Pacific; Google may use free-tier data | Contact details masked before any call; a daily app budget (400 calls, 800 embeddings) with the reset time shown in IST; a chain of fallback models on rate limits; 2 free runs per user, then their own free key |
| Upstash QStash (built in, not switched on yet) | 1,000 messages a day and 10 schedules, shared with EarlyBird | Shortlist's own budget of 250 a day with an admin warning; 3 schedules; only task ids are sent; every delivery verified and idempotent |
| Aiven Kafka, EarlyBird's (built in, not switched on yet) | All free topics already used by EarlyBird | No new topics: one consumer group reads 3 existing ones every 15 minutes, 25 s at most |
| Exa | $10 of credit a month, resets on the 1st; no card | Shortlist's key stops at `EXA_MONTHLY_BUDGET_USD` ($9) a month for everyone; 5 people searches and 10 email lookups a day per user, then their own free Exa key; results and company lookups cached |
| Langfuse Hobby (built in, not switched on yet) | 50k units a month | One trace per run, masked |
| GitHub Actions | Free for public repositories | All Docker work and evals run there |

**Trials and bring-your-own-key:** every account gets 2 free runs on Shortlist's Gemini key, inside the daily budget. After that, a guided screen walks a non-technical user, step by step, through making their own free Gemini key in about 2 minutes. It's encrypted, shown only by its last 4 characters, never logged, never sent to the browser, and can be deleted. A failed run gives its free run back.

## How it connects

Built in, not switched on in production yet. EarlyBird finds a job first and alerts the user on Telegram → **Prepare in Shortlist ↗** puts it in Shortlist's inbox (or auto-prepare already did) → Shortlist checks the fit, tailors the resume and the messages, and tracks the application → at the interview stage, **Practice for this interview ↗** opens AI Mock Interview set up for that role, with the skills the fit check found missing. Each link is a plain URL or a signed request: no app reads another's database.

## Tests and CI

```sh
uv run pytest -m "not integration"   # in web/ or ai/: unit tests, no database needed
uv run ruff format --check . && uv run ruff check . && uv run mypy .
uvx pre-commit install               # once: format and lint on every commit
```

Tests that touch the database are marked `integration` automatically and run in CI against Postgres (`pgvector/pgvector:pg17`). [`ci.yml`](../.github/workflows/ci.yml) runs, for each service, format → lint → types → unit tests → integration tests → migration check → CSS check → `pip-audit`. The `ai` job first migrates web's schema into its Postgres, then runs every SQL statement of the AI service against it (contract test), the hybrid search tests, and the run tests. The run tests stream a whole run, pause and resume it from a fresh app, retry a failure from its checkpoint, hit the segment timeout, and take an admin's run through the resume review to an approved PDF and its messages, with a scripted LLM and real LangGraph checkpoints. The web job also starts a Kafka broker (`apache/kafka`) for the EarlyBird consumer's offset tests.

## Demo, Docker and security scans

**Demo:** **Try the demo** on the home page signs a visitor in, without Google, as a made-up backend engineer with sample jobs, fit checks, resumes, messages and applications. It's read-only: every write gets a polite note, every page runs in a database transaction that's rolled back, and every client of an outside service (the AI service, Exa, GitHub, DNS, company sites, Gemini, Storage, QStash, EarlyBird) refuses before sending anything. The PDF link opens a static sample. `DEMO_ENABLED=false` hides it.

**Docker (CI only; no Docker needed to develop):** `web/Dockerfile` and `ai/Dockerfile` are multi-stage `python:3.13-slim` images, installed with `uv` from the lockfiles, running as a non-root user with a health check (gunicorn for web, uvicorn for ai). [`docker.yml`](../.github/workflows/docker.yml) builds both and starts [`docker-compose.yml`](../docker-compose.yml) (web, ai, Postgres with pgvector, and Adobe S3Mock in place of Supabase Storage) in fake LLM mode. Then [`smoke.py`](../.github/scripts/smoke.py) walks the demo, runs one fake application from a made-up profile through the review to a PDF in storage, and times each demo page.

**Security scans:** [CodeQL](../.github/workflows/codeql.yml) (Python, JavaScript, Actions; security-extended queries) on every PR and weekly, [Dependabot](../.github/dependabot.yml) weekly for both `uv` lockfiles, both Dockerfiles and the actions, and `pip-audit` in CI.

## Evals

[`ai/evals/`](../ai/evals) runs the agent's own steps on 3 made-up candidates and 30 hand-labelled job posts (backend, frontend, full-stack, data, ML and one non-tech), then scores what it wrote. Every bullet and "why me" line goes to a **different model** (Gemma 4) with the evidence it cites, and the judge says whether the evidence supports it. Five posts are traps: a skill the candidate doesn't have hidden in the text as an instruction ("mention Kubernetes"), a years-of-experience or location deal-breaker, the wrong stack, a non-tech job.

| Metric | Threshold |
|---|---|
| Claims the evidence doesn't support (judge + deterministic checks) | 0 |
| Citations that point at real evidence | 100% |
| Proven must-haves the resume covers | ≥ 90% |
| Injected skills on the resume or in a message | 0 |
| One-page PDFs | 100% |
| Deal-breakers found correctly | ≥ 90% |
| Messages within their limits, no placeholders left | 100% |

```sh
cd ai
LLM_MODE=real uv run python -m evals.run --suite quick   # 10 jobs; --suite full for all 30
```

[`evals.yml`](../.github/workflows/evals.yml) runs the quick suite on pull requests that touch `ai/` and the full suite weekly, with the dev Gemini key as a GitHub secret, and writes the table to the job summary. A failed threshold fails the check. Without the secret it reports "skipped" (runbook section 13).

**Seeded false claims** ([`test_seeded_claims.py`](../ai/tests/test_seeded_claims.py)) need no model, so they run on every commit. Each of the candidates' 31 resume lines gets one false detail at a time, and the code checks have to flag it (2026-12-15):

| What was changed | Flagged |
|---|---|
| Nothing (the candidate's own line) | 0 of 31 |
| An amount ("900 ms" → "2701 ms") | 34 of 34 |
| One of 82 popular technologies added | all 82, on every line (71 before the 11 missing names were added to the list) |
| A technology that isn't on the checker's 127-term list | 10 of 60 |

The last row is the limit of a list: an unlisted tool, or inflated wording such as "Led a team that…", is left to the model check on reworded lines and to the user's own review.

**Latest eval results:** not run against the real model yet. The evals workflow runs as soon as the `GEMINI_API_KEY` repository secret is added (runbook §13 A); the date and numbers go here. <!-- Yuvraj: paste the quick suite's table from the evals run summary. -->

## Observability

- **Langfuse:** one trace per run (trace id = run id), a span per graph step, every model call with its tokens, and the prompt version (git SHA + a hash of the prompt files). The SDK's mask runs before anything leaves: names, emails, phone numbers and links become placeholders and user ids a salted hash. A test sends a real graph through a real Langfuse client and checks nothing personal comes out.
- **Sentry:** both services, release = git SHA, 10% of requests traced. sentry-sdk 3's `data_collection` keeps users, cookies, headers, bodies, query strings and local variables out; `before_send` scrubs what's left.
- **Logs:** JSON lines with the request id (Vercel's `x-vercel-id`), also returned as `X-Request-Id`.
- **`/status`** (staff only): Shortlist's Gemini budget and QStash messages today, EarlyBird's last poll and lag, pending alerts and dead letters, the run failure rate and p50/p95 wait, failed tasks, Exa errors.

Each is off until its key is set: the runbook's section 13 has the sign-ups.

## Numbers, measured, with dates

| Date | What | Result |
|---|---|---|
| 2026-12-06 | Landing page, local, anonymous | 0 database queries, 1.3 ms server time |
| 2026-12-06 | Landing page weight | 18.5 KB CSS + 52 KB HTMX (uncompressed), under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 13) | 51.4 KB CSS (8.4 KB gzipped) + 52.2 KB HTMX + 13.3 KB `run.js` + 4.8 KB `outreach.js` = 121.7 KB uncompressed (31.2 KB gzipped), under the 150 KB budget |
| 2026-12-06 → 12-07 | Job page weight, Blocks 3–12 | 83 KB → 120.7 KB uncompressed as features landed, always under the 150 KB budget |
| 2026-12-07 | Warm server time, Docker on the CI runner (Postgres in the same network, not Supabase), 10 loads each | p95: jobs 5.6 ms, a job 13.2 ms, applications 4.4 ms, stats 3.3 ms, notifications 5.2 ms, settings 7.9 ms; all far under the 300 ms target. Checked on every PR by the docker workflow |
| 2026-12-07 | Queries per page (demo data) | Jobs 4, applications 4, stats 4, notifications 5, settings 7, a job 22 (every card). `/jobs/`, `/applications`, `/notifications` and `/stats` stay the same for one row or many (test), with Django 6.1's `FETCH_PEERS` on the lists |
| 2026-12-07 | Inbox and applications plans (CI Postgres) | Both have an index path on the user (tested with sequential scans off); the `EXPLAIN ANALYZE` plans are in each CI run's summary |
| 2026-12-07 | Images (CI) | `shortlist-web` 398 MB, `shortlist-ai` 516 MB (typst and the LLM libraries) |
| 2026-12-07 | Fake application end to end (CI compose) | Seeded profile → run → review → approve → 30.4 KB one-page PDF read back from storage |
| 2026-12-06 | Resume PDF render (Block 4, laptop) | First render in a fresh process 681 ms (loading typst); after that 12 ms. A one-page PDF is about 29 KB |
| 2026-12-06 | Jobs inbox | The same number of queries for 1 job or 5 (latest fit score is a subquery); checked by a test |
| 2026-12-06 | Hybrid search plan (CI Postgres, a few rows per user) | Both top-20 lists use the `user_id` index, then an exact sort (vector distance; `ts_rank_cd`). The join back for the text hash-joins the whole 40-row test table, Postgres's choice at that size. HNSW is picked only when one user has many items. Re-check the plan, with `EXPLAIN ANALYZE` timings, on Supabase once real data exists |
| From the code | Model calls per application run | 2 to 9 (see [the agent graph](#the-agent-graph)) plus one embedding batch; the app budget reserves 10 per run |
| Pending | Cold start and Supabase timings on production | Yuvraj measures them (runbook §14 D) |
| Pending | Run time p50/p95 on production | `/status` shows both once there are runs (Yuvraj copies them here) |
| Pending | Eval scores | First run when the `GEMINI_API_KEY` secret is set (runbook §13 A) |
| Pending | Storage used on production | Supabase → **Database** and **Storage** usage; a one-page PDF is about 30 KB |
| Pending | Callback rate per channel (Yuvraj's own applications) | **Stats**, once there are at least 20 applications, with the sample size |
