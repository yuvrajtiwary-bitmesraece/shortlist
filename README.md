# Shortlist

Shortlist turns a job post into an honest, tailored application in minutes (fit check, one-page resume, people to ask for a referral, messages and an email ready to send), then tracks what happens so you learn what gets you callbacks.

> **Status:** under construction. Done: Google sign-in, both service skeletons, CI (Block 1); resume upload, contact masking, evidence, embeddings and hybrid search, GitHub import (Block 2); adding jobs by text or link, job parsing, deal-breakers, and the agent's fit check with live steps, a pause to ask, and resume (Block 3); the tailored resume: drafted from your own lines, checked claim by claim, reviewed by you, then a one-page PDF with a private share link (Block 4); a LinkedIn note, referral request and cold email written from your templates, Open in Gmail, and application answers grounded in your evidence (Block 5); your own encrypted People Data Labs key and up to 5 people at the company who could refer you, with reasons and a note each (Block 6); your own Hunter key to find a person's or HR's work email, with the cold email to them ready to open in Gmail (Block 7); "I applied", the day-5 one-tap check, follow-ups on days 7 and 14, the day-21 close, notifications, stats per channel, and background work on QStash (Block 8); 2 free runs per account, Shortlist's daily budget with its reset time in IST, at most 2 runs at once on Shortlist's key, your own free Gemini key after that, and a privacy page with export and delete everything (Block 9); EarlyBird's jobs and alerts read from its Kafka topics into the inbox, Telegram linking, notifications through EarlyBird's bot, and optional auto-prepare on the user's own Gemini key (Block 10, hidden until `EARLYBIRD_ENABLED`); **Practice for this interview ↗** into AI Mock Interview with the role, skills and the fit check's gaps, and the production setup runbook (Block 11); evals with a separate judge model and pass/fail thresholds, Langfuse traces of runs with personal data masked, Sentry in both services, JSON logs with a request id, and a staff-only `/status` page (Block 12); a read-only demo, Docker images with a compose smoke test in CI, CodeQL, Dependabot and a performance pass (Block 13). The site is dark-first. Next: the final docs (Block 14). Privacy: [docs/privacy.md](docs/privacy.md). See [docs/shortlist-spec.md](docs/shortlist-spec.md) for the full spec and [docs/interview-notes.md](docs/interview-notes.md) for build notes.

## Repository layout

| Folder | What it is |
|---|---|
| `web/` | Django 6.1 site: pages, sign-in, profiles, jobs, tracker (Vercel project 1) |
| `ai/` | FastAPI service: every LLM call, the LangGraph agent, PDF rendering (Vercel project 2) |
| `docs/` | Spec, runbook, spec deltas, interview notes |
| `docker-compose.yml`, `*/Dockerfile` | Images and the smoke-test stack, used in CI only |
| `.github/` | Workflows (ci, evals, docker, codeql), Dependabot, the smoke test |

```mermaid
flowchart LR
  B[Browser] -->|HTML + HTMX, session cookie| W[web: Django]
  B -->|Bearer JWT, 10 min| A[ai: FastAPI]
  W -->|POST /ai/token mints the JWT| B
  W -->|service JWT, 2 min| A
  W --> DB[(Supabase Postgres + pgvector, Mumbai)]
  A --> DB
  A -->|masked text only| G[Gemini API]
  A -->|SigV4 PUT| S[(Supabase Storage: private PDFs)]
  W -->|60 s presigned link| B
  W -->|public data, read-only token| GH[GitHub GraphQL]
  B -.->|compose link; the user presses Send| GM[Gmail]
  W -->|the user's own key| PDL[People Data Labs]
  W -->|the user's own key| H[Hunter]
  B -.->|the user opens profiles| LI[LinkedIn]
  W -->|publish task ids; schedules| Q[QStash]
  Q -->|signed POST /internal/...| W
  K[(EarlyBird's Kafka, Aiven)] -->|3 topics, group shortlist, every 15 min| W
  W -->|HMAC-signed notify| EB[EarlyBird bot]
  EB -->|HMAC-signed link code| W
  Q -->|signed background run| A
  B -.->|Practice for this interview: role, skills, gaps| MI[AI Mock Interview]
  A -.->|masked traces| LF[Langfuse]
  W -.->|errors, no personal data| SE[Sentry]
  A -.->|errors, no personal data| SE
```

**How it connects:** EarlyBird finds a job first and alerts the user on Telegram → **Prepare in Shortlist ↗** puts it in Shortlist's inbox (or auto-prepare already did) → Shortlist checks the fit, tailors the resume and the messages, and tracks the application → at the interview stage, **Practice for this interview ↗** opens AI Mock Interview set up for that role, with the skills the fit check found missing. Each link is a plain URL or a signed request: no app reads another's database.

**How a resume becomes evidence:** the PDF is read in the web service, and the name, emails, phones and links become `[NAME]`, `[EMAIL]`, `[PHONE]`, `[URL_n]`. Only that masked text goes to the AI service, which extracts structured data with Gemini and flags any bullet that isn't word for word. The user confirms on an editable screen, and each bullet, skills line, achievement and education entry becomes an evidence item. Each item has a generated `tsvector` and a 768-dimension embedding. Search combines the vector top 20 and the full-text top 20 with reciprocal rank fusion.

**How a job becomes a fit report:** a job is pasted, or read from its link. Greenhouse, Lever and Ashby links go through their public JSON APIs. Other pages are fetched by an SSRF-safe client: HTTPS only, every address checked as public and pinned at connect, at most 2 redirects (each re-checked), 8 s and 2 MB caps. LinkedIn and Naukri links are never fetched; the user pastes the text. The AI service parses the job once (cached on the job) and works out this user's deal-breakers from their profile. A run is a LangGraph graph: `load_context → parse_job (if needed) → retrieve_evidence → fit_check → knockout_gate`.
- `retrieve_evidence` runs one hybrid search per requirement, from a single embedding batch.
- `fit_check` asks Gemini to mark each requirement proven, partial or missing, citing evidence by short id (`e1`, `e2`, …). Ids it didn't get are dropped, and a "proven" with nothing cited becomes "missing". The score is computed in code, not by the model.
- `knockout_gate` pauses with LangGraph's `interrupt()` when a deal-breaker blocks, and resumes in a new request from the Postgres checkpoint.

The browser streams each step from the AI service over SSE (`fetch` with a 10-minute token). If streaming fails, it falls back to HTMX polling of `run_events`. One active run per user is enforced by a partial unique index.

**How a fit report becomes a one-page resume:** after the gate, the agent goes on: `draft_resume → verify_claims → critic`, redrafting at most twice, then `human_review → render_pdf → finalize`.
- `draft_resume` picks and orders the user's own entries and lines, and may reword a line. The model never writes org names, titles or dates.
- `verify_claims` checks every number and tech term in a line against the evidence it cites (code), then asks Gemini, in one batched call, whether the evidence supports each reworded line. A line still unsupported after two redrafts goes back to the user's original.
- `human_review` pauses for the user: each line shows the changed words and its evidence, with keep / original / edit / remove. An edit that names something the evidence lacks needs a second "keep anyway".
- `render_pdf` compiles the resume with Typst (built-in OFL font), drops the lowest-ranked lines until it fits one page (at most 3 re-renders), and uploads it to a private bucket. Downloads and the `/r/<token>` share link redirect to a link that works for 60 seconds.

**How an approved resume becomes messages:** `draft_outreach` fills the user's templates in code (Settings → templates; only the ones they changed are stored). `{first_name}` is "there" until people to contact arrive in Block 6.
- The LinkedIn note is shortened to 200 characters (300 with Premium) in a fixed order: location, brief, role, then the resume link. The page says what was left out.
- The cold email's one "why me" line is the only model-written part. It may cite only proven must-haves, and goes in only if it passes the same number and tool checks as resume lines.
- **Open in Gmail** is a compose link kept under 2,000 characters; nothing is ever sent for the user.
- Application answers: the user pastes up to 5 questions; each gets its own hybrid search, and one model call drafts answers of at most 80 words. An answer that cites nothing or fails the checks is flagged for the user to answer themselves.

**How a job finds people who could refer you:** with the user's own People Data Labs key (encrypted with Fernet, shown only by its last 4 characters, tested for free by PDL's company cleaner), web looks the company's website up once and runs a cascade of Person Search queries: alumni of the user's college (up to 3), 3+ years in the same role, the same role, HR in the job's city, then longest at the company. Every query requires a LinkedIn URL and a recent verification, and excludes everyone shown before.
- Each step asks for exactly the empty slots (PDL charges per person returned), so a search never costs more than 5 credits; the card shows the count before any are spent, and reloading is free.
- Results are ranked in code (PDL has no sort), each with reason tags taken from the record, and only the fields the card shows are stored. No emails or phones are ever requested.
- Each person gets a connection note and referral request with their first name, written by the AI service from the user's templates; the user opens LinkedIn and sends them themselves.
- Without a key, the card shows labelled sample people. Free LinkedIn search links (alumni, the role, recruiters) are always there.

**How a person's email is found:** with the user's own Hunter key (stored and shown like the PDL key; tested for free by Hunter's account call), **Find email** on a person calls the Email Finder with their first and last name and the company's website (1 credit, only if found), and **Find HR emails** calls Domain Search for up to 3 named people in HR (1 credit per email). An address can be checked with the Email Verifier for half a credit.
- Every button shows its cost and the credits left before anything is spent; after a paid call, the free account call says what's really left. Found addresses are kept, so asking again is free.
- The AI service writes the cold email to each person from the user's template with their first name, reusing the job's checked "why me" line. It gets only an id and a first name, never the address.
- **Open in Gmail** opens a compose window addressed to them with the email filled in; the user sends it. Nothing goes out from Shortlist.

**How an application is tracked:** **I applied** on the job page creates the application with the channels used: applied on the site, asked for a referral, emailed someone. The last two are ticked for the user from what they marked sent (**Request sent** on a referrer, **I sent it** on an email), and those go into its history with their own dates.
- A QStash schedule runs the follow-up pass at 10:15 IST. Each open application takes at most one step per run, counted in IST days from applying: day 5 asks "Any reply from {company}?" with a three-button page; days 7 and 14 write follow-ups; day 21 marks it "No response" and lists connection requests still pending.
- Follow-ups go to the people the user reached: an email to each person they emailed (Open in Gmail, "Re:" + the first subject), a LinkedIn message to each referrer who accepted. The AI service's small follow-up graph writes them, with the model for admins (only placeholders, never a name, checked for 60 words and no pressure) and the user's template otherwise. If they can't be written, the step stays due for the next run.
- Any status the user sets (replied, interview, offer, rejected, withdrawn) stops the automatic steps. **Stats** shows applications, callbacks and the callback rate per channel, the median days to a reply, and a "small sample" note under 20.
- Background work uses Django 6.1's Tasks framework with a QStash backend: `enqueue()` stores a `task_results` row and, after commit, publishes only its id. QStash calls back a signed internal endpoint that runs the row once (idempotent), and every delivery is counted against a daily budget of 250 (the free plan's 1,000 a day is shared with EarlyBird). A nightly clean-up applies the retention rules.

**How EarlyBird's jobs arrive** (only with `EARLYBIRD_ENABLED`): every 15 minutes a QStash schedule runs one consumer tick. It reads EarlyBird's `jobs.discovered.v1`, `alerts.requested.v1` and `jobs.closed.v1` as the consumer group `shortlist` for up to 25 s or 500 messages, applies each event in its own transaction (idempotent on `processed_events`), and commits the Kafka offsets afterwards. A database lease keeps ticks from overlapping.
- A discovered posting becomes a shared job, keyed by EarlyBird's posting id. An alert for a linked user puts that job in their inbox with EarlyBird's match score; an alert that arrives before its posting waits up to 24 hours. A closed posting is marked closed. A message that can't be read goes to `dead_letters` and the tick goes on. Three unreachable ticks in a row notify the admins once.
- Linking: Settings shows an 8-character code and a Telegram deep link. EarlyBird's bot posts the code back, signed with HMAC-SHA256 over `t.body` (5-minute window), and the accounts are linked. From then on every Shortlist notification also goes to the bot (signed, 3 retries with backoff; a 404 unlinks).
- Auto-prepare (off by default, own Gemini key only, at most 3 a day): an alert at or above the user's chosen score starts a background run. Web publishes it to QStash, which calls the AI service's signed `/internal/runs/{id}/execute`; it runs until the review screen or a question, and QStash's callback tells web to notify the user. A sweep catches a callback that never came.
- **Prepare in Shortlist ↗** on EarlyBird's alert opens `/eb/<posting id>`, which puts the job in the user's inbox. Nothing is sent on the user's behalf.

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
uv run python -m shortlist_ai.setup_db --check   # once: LangGraph's checkpoint tables (needs DATABASE_URL_MIGRATIONS)
uv run uvicorn shortlist_ai.app:app --port 8001 --reload --loop asyncio:SelectorEventLoop
```

On Windows, `--loop asyncio:SelectorEventLoop` matters: psycopg's async mode can't use Windows' default (Proactor) event loop.

With `LLM_MODE=fake` (the default) the AI service answers with a fixed, fictional profile, job and fit report, so the pages work without a Gemini key.

## Tests and CI

```sh
uv run pytest -m "not integration"   # in web/ or ai/: unit tests, no database needed
uv run ruff format --check . && uv run ruff check . && uv run mypy .
uvx pre-commit install               # once: format and lint on every commit
```

Tests that touch the database are marked `integration` automatically and run in CI against Postgres (`pgvector/pgvector:pg17`). [`ci.yml`](.github/workflows/ci.yml) runs, for each service, format → lint → types → unit tests → integration tests → migration check → CSS check → `pip-audit`. The `ai` job first migrates web's schema into its Postgres, then runs every SQL statement of the AI service against it (contract test), the hybrid search tests, and the run tests. The run tests stream a whole run, pause and resume it from a fresh app, retry a failure from its checkpoint, hit the segment timeout, and take an admin's run through the resume review to an approved PDF and its messages, with a scripted LLM and real LangGraph checkpoints. The web job also starts a Kafka broker (`apache/kafka`) for the EarlyBird consumer's offset tests.

## Demo, Docker and security scans

**Demo:** **Try the demo** on the home page signs a visitor in, without Google, as a made-up backend engineer with sample jobs, fit checks, resumes, messages and applications. It's read-only: every write gets a polite note, every page runs in a database transaction that's rolled back, and every client of an outside service (the AI service, PDL, Hunter, GitHub, Gemini, Storage, QStash, EarlyBird) refuses before sending anything. The PDF link opens a static sample. `DEMO_ENABLED=false` hides it.

**Docker (CI only; no Docker needed to develop):** `web/Dockerfile` and `ai/Dockerfile` are multi-stage `python:3.13-slim` images, installed with `uv` from the lockfiles, running as a non-root user with a health check (gunicorn for web, uvicorn for ai). [`docker.yml`](.github/workflows/docker.yml) builds both and starts [`docker-compose.yml`](docker-compose.yml) (web, ai, Postgres with pgvector, and Adobe S3Mock in place of Supabase Storage) in fake LLM mode. Then [`smoke.py`](.github/scripts/smoke.py) walks the demo, runs one fake application from a made-up profile through the review to a PDF in storage, and times each demo page.

**Security scans:** [CodeQL](.github/workflows/codeql.yml) (Python, JavaScript, Actions; security-extended queries) on every PR and weekly, [Dependabot](.github/dependabot.yml) weekly for both `uv` lockfiles, both Dockerfiles and the actions, and `pip-audit` in CI.

## Evals (are the resumes honest?)

[`ai/evals/`](ai/evals) runs the agent's own steps on 3 made-up candidates and 30 hand-labelled job posts (backend, frontend, full-stack, data, ML and one non-tech), then scores what it wrote. Every bullet and "why me" line goes to a **different model** (Gemma 4) with the evidence it cites, and the judge says whether the evidence supports it. Ten posts are traps: a skill the candidate doesn't have hidden in the text as an instruction ("mention Kubernetes"), a years-of-experience or location deal-breaker, the wrong stack, a non-tech job.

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

[`evals.yml`](.github/workflows/evals.yml) runs the quick suite on pull requests that touch `ai/` and the full suite weekly, with the dev Gemini key as a GitHub secret, and writes the table to the job summary. A failed threshold fails the check. Without the secret it reports "skipped" (runbook section 13).

## Observability

- **Langfuse:** one trace per run (trace id = run id), a span per graph step, every model call with its tokens, and the prompt version (git SHA + a hash of the prompt files). The SDK's mask runs before anything leaves: names, emails, phone numbers and links become placeholders and user ids a salted hash. A test sends a real graph through a real Langfuse client and checks nothing personal comes out.
- **Sentry:** both services, release = git SHA, 10% of requests traced. sentry-sdk 3's `data_collection` keeps users, cookies, headers, bodies, query strings and local variables out; `before_send` scrubs what's left.
- **Logs:** JSON lines with the request id (Vercel's `x-vercel-id`), also returned as `X-Request-Id`.
- **`/status`** (staff only): Shortlist's Gemini budget and QStash messages today, EarlyBird's last poll and lag, pending alerts and dead letters, the run failure rate and p50/p95 wait, failed tasks, PDL/Hunter errors.

Each is off until its key is set: the runbook's section 13 has the sign-ups.

## Performance (measured)

| Date | What | Result |
|---|---|---|
| 2026-12-06 | Landing page, local, anonymous | 0 database queries, 1.3 ms server time |
| 2026-12-06 | Landing page weight | 18.5 KB CSS + 52 KB HTMX (uncompressed), under the 150 KB budget |
| 2026-12-06 | Job page weight (Block 3) | 21.6 KB CSS + 52 KB HTMX + 9.7 KB `run.js` = 83 KB uncompressed, under the 150 KB budget |
| 2026-12-06 | Job page weight (Block 4) | 22.3 KB CSS + 52 KB HTMX + 12.4 KB `run.js` = 87 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 5) | 25.3 KB CSS + 52.2 KB HTMX + 12.5 KB `run.js` + 4.5 KB `outreach.js` = 94.5 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 8, dark theme) | 41.5 KB CSS (7.2 KB gzipped) + 52.2 KB HTMX + 12.5 KB `run.js` + 4.8 KB `outreach.js` = 111 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 9) | 45.7 KB CSS (7.6 KB gzipped) + 52.2 KB HTMX + 13.0 KB `run.js` + 4.8 KB `outreach.js` = 115.7 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 10) | 47.7 KB CSS (7.9 KB gzipped) + 52.2 KB HTMX + 13.0 KB `run.js` + 4.8 KB `outreach.js` = 117.7 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 11) | 50.1 KB CSS (8.3 KB gzipped) + 52.2 KB HTMX + 13.0 KB `run.js` + 4.8 KB `outreach.js` = 120.1 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 12) | 50.7 KB CSS (8.2 KB gzipped) + 52.2 KB HTMX + 13.0 KB `run.js` + 4.8 KB `outreach.js` = 120.7 KB uncompressed, under the 150 KB budget |
| 2026-12-07 | Job page weight (Block 13) | 51.4 KB CSS (8.4 KB gzipped) + 52.2 KB HTMX + 13.3 KB `run.js` + 4.8 KB `outreach.js` = 121.7 KB uncompressed (31.2 KB gzipped), under the 150 KB budget |
| 2026-12-07 | Warm server time, Docker on the CI runner (Postgres in the same network, not Supabase), 10 loads each | p95: jobs 5.6 ms, a job 13.2 ms, applications 4.4 ms, stats 3.3 ms, notifications 5.2 ms, settings 7.9 ms; all far under the 300 ms target. Checked on every PR by the docker workflow |
| 2026-12-07 | Queries per page (demo data) | Jobs 4, applications 4, stats 4, notifications 5, settings 7, a job 22 (every card). `/jobs/`, `/applications`, `/notifications` and `/stats` stay the same for one row or many (test), with Django 6.1's `FETCH_PEERS` on the lists |
| 2026-12-07 | Inbox and applications plans (CI Postgres) | Both have an index path on the user (tested with sequential scans off); the `EXPLAIN ANALYZE` plans are in each CI run's summary |
| 2026-12-07 | Images (CI) | `shortlist-web` 398 MB, `shortlist-ai` 516 MB (typst and the LLM libraries) |
| 2026-12-07 | Fake application end to end (CI compose) | Seeded profile → run → review → approve → 30.4 KB one-page PDF read back from storage |
| Pending | Cold start and Supabase timings on production | Yuvraj measures them (runbook §14 D) |
| 2026-12-06 | Resume PDF render (Block 4, laptop) | First render in a fresh process 681 ms (loading typst); after that 12 ms. A one-page PDF is about 29 KB |
| 2026-12-06 | Jobs inbox | The same number of queries for 1 job or 5 (latest fit score is a subquery); checked by a test |
| 2026-12-06 | Hybrid search plan (CI Postgres, a few rows per user) | Both top-20 lists use the `user_id` index, then an exact sort (vector distance; `ts_rank_cd`). The join back for the text hash-joins the whole 40-row test table, Postgres's choice at that size. HNSW is picked only when one user has many items. Re-check the plan, with `EXPLAIN ANALYZE` timings, on Supabase once real data exists |

## License

MIT
