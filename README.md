# Shortlist

**Turn a job post into an honest, tailored application in minutes, then track what gets you callbacks.**

Shortlist checks your fit against a job using only what's in your own resume, writes a one-page resume where every line cites your evidence, finds people who could refer you, drafts the messages, and follows up on schedule. You send everything yourself; nothing is invented and nothing is sent for you.

<!-- Yuvraj: after the production deploy, replace the three "coming soon" items below (runbook §12, §14). -->
**Live site:** coming soon · **Demo, no sign-in:** coming soon (the live site → **Try the demo**) · **Video (60–90 s):** coming soon

> **Status:** all build blocks (0–14) are done and every workflow is green. Going live is a short list of sign-ups and settings, written step by step in [the runbook](docs/runbook.md). The site is dark-first, in Shortlist's own look: ink and iris (black and violet), Geist type, and a logo of a list narrowing to a spark.

## How it works

1. **Your resume becomes evidence.** Upload a PDF. Your name, emails, phone numbers and links are replaced with placeholders *before* anything reaches the AI. You confirm what was extracted, and each line becomes a searchable piece of evidence. You can also import your public GitHub work.
2. **A job becomes a fit check.** Paste a job or its link (or get it from EarlyBird). Gemini marks each requirement proven, partial or missing, citing your evidence. The score is computed in code, and deal-breakers (years of experience, seniority, location, a required degree) pause the run and ask you first.
3. **A one-page resume, checked line by line.** The agent picks and rewords only your own lines. Every number and tool is checked against the evidence it cites, then a second model call checks each reworded line. You review every change (keep, original, edit, remove) before a Typst PDF is made, with a private share link.
4. **People and messages.** People at the company who could refer you, found in public profiles with Exa (5 free searches a day, then your own free Exa key), and their work emails from public pages, with no key. Shortlist writes the LinkedIn note, referral request and cold email from your templates. **Open in Gmail** fills in a draft. You press Send.
5. **Tracking that learns.** **I applied** starts the clock: a one-tap "any reply?" check on day 5, follow-ups on days 7 and 14, a close on day 21. **Stats** shows your callback rate per channel (applied on the site, referral, cold email).

Each step in detail: [docs/how-it-works.md](docs/how-it-works.md).

### Architecture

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
  W -->|Shortlist's key, then the user's own| X[Exa]
  W -->|public pages, as robots.txt allows| CS[Company websites]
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

### The agent graph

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
- Progress streams to the browser over SSE; if streaming fails, the page polls instead ([ADR 8](docs/adr/0008-live-progress-sse-with-polling-fallback.md)).

## Nothing invented

The core promise: every claim on the resume and in a message can be traced to something you wrote. Four layers enforce it ([ADR 3](docs/adr/0003-nothing-invented.md)):

1. **Evidence only.** The model sees your evidence with short ids and must cite them. It picks and rewords your lines; it never writes company names, titles or dates. Ids it wasn't given are dropped, and a "proven" with nothing cited becomes "missing".
2. **Deterministic checks.** Every number and known tech term in a line must appear in the evidence it cites. A line that fails is redrafted (at most twice), then falls back to your original wording.
3. **A model check.** Reworded lines go to Gemini in one batched call with their evidence: does the evidence support this line?
4. **You review.** Each line shows what changed and its evidence. An edit that names something the evidence lacks needs a second "keep anyway", and the AI service re-checks it, so a crafted request can't skip the warning.

**Evals** measure it with a different model as the judge (Gemma 4), on 3 made-up candidates and 30 hand-labelled job posts, 5 of them traps (an instruction to "mention Kubernetes" hidden in the post, a years or location deal-breaker, the wrong stack, a non-tech job). With the `GEMINI_API_KEY` secret set, a failed threshold fails the check: 0 unsupported claims and 0 injected skills, among others ([thresholds](#evals)).

**Latest eval results:** not run against the real model yet. The evals workflow runs as soon as the `GEMINI_API_KEY` repository secret is added (runbook §13 A); the date and numbers go here. <!-- Yuvraj: paste the quick suite's table from the evals run summary. -->

## Stack

| Part | Choice |
|---|---|
| Web | Django 6.1 (sign-in with django-allauth and Google; the Tasks framework), HTMX 2.0, Tailwind CSS 4.3, no JavaScript build step, self-hosted Geist fonts (OFL) |
| AI service | FastAPI, LangGraph 1.2 with Postgres checkpoints, the google-genai SDK, psycopg 3 (async) |
| Models | Gemini 3.5 Flash-Lite (fallback: 3.1 Flash-Lite), Gemini Embedding 2 (768 dimensions), Gemma 4 31B as the eval judge |
| Data | Supabase Postgres with pgvector (HNSW) and full-text search, combined with reciprocal rank fusion; Supabase Storage (S3 API) for private PDFs |
| PDF | Typst (Python bindings), XCharter (free Bitstream Charter licence) |
| Background work | Django Tasks with a QStash backend; QStash schedules |
| EarlyBird link | Kafka consumer (confluent-kafka), HMAC-signed webhooks |
| Hosting | Vercel Hobby, two projects in Mumbai (`bom1`); Python 3.13 |
| Quality | GitHub Actions: ruff, mypy, pytest with Postgres, evals, CodeQL, Dependabot, `pip-audit`, a Docker Compose smoke test |
| Observability | Langfuse (masked traces), Sentry (no personal data), JSON logs, a staff-only `/status` page |

**Why Django + FastAPI?** The site is ordinary web work: sign-in, forms, lists, the admin, migrations, CSRF. Django does all of it well and keeps the pages server-rendered and light. The AI work is different: a stateful agent, long streamed responses, heavy libraries. FastAPI streams naturally, and keeping LangChain, typst and google-genai out of the web project keeps the site's functions small and fast to start. Both share one Postgres; Django owns every migration, and a CI contract test runs each of the AI service's SQL statements against web's schema ([ADR 1](docs/adr/0001-two-services.md)).

## Running on free tiers

No service here is paid, and billing is never turned on. Limits checked in December 2026 ([spec §2](docs/shortlist-spec.md), [spec deltas](docs/spec-deltas.md)).

| Service | Free limit that matters | How Shortlist copes |
|---|---|---|
| Vercel Hobby | 300 s per request, 4.5 MB bodies, one region, non-commercial use | Two projects in Mumbai; the web project has no AI libraries; each agent segment has a 150 s limit, and a retry resumes from its checkpoint; resumes ≤ 3 MB |
| Supabase Free | 500 MB database, 1 GB storage, pauses after a week idle, no backups | A nightly task applies retention rules and keeps the project active; the transaction pooler for requests; manual `pg_dump` backups (runbook §15) |
| Gemini API free tier | Per-project daily and per-minute limits (shown in AI Studio), reset at midnight Pacific; Google may use free-tier data | Contact details masked before any call; a daily app budget (400 calls, 800 embeddings) with the reset time shown in IST; a fallback model on rate limits; 2 free runs per user, then their own free key |
| Upstash QStash | 1,000 messages a day and 10 schedules, shared with EarlyBird | Shortlist's own budget of 250 a day with an admin warning; 3 schedules; only task ids are sent; every delivery verified and idempotent |
| Aiven Kafka (EarlyBird's) | All free topics already used by EarlyBird | No new topics: one consumer group reads 3 existing ones every 15 minutes, 25 s at most |
| Exa | $10 of credit a month, resets on the 1st; no card | Shortlist's key stops at `EXA_MONTHLY_BUDGET_USD` ($9) a month for everyone; 5 people searches and 10 email lookups a day per user, then their own free Exa key; results and company lookups cached |
| Langfuse Hobby | 50k units a month | One trace per run, masked |
| GitHub Actions | Free for public repositories | All Docker work and evals run there |

**Trials and bring-your-own-key:** every account gets 2 free runs on Shortlist's Gemini key, inside the daily budget. After that, a guided screen with pictures of each step walks a non-technical user through making their own free Gemini key in about 2 minutes. It's encrypted, shown only by its last 4 characters, never logged, never sent to the browser, and can be deleted. A failed run gives its free run back.

## How it connects

EarlyBird finds a job first and alerts the user on Telegram → **Prepare in Shortlist ↗** puts it in Shortlist's inbox (or auto-prepare already did) → Shortlist checks the fit, tailors the resume and the messages, and tracks the application → at the interview stage, **Practice for this interview ↗** opens AI Mock Interview set up for that role, with the skills the fit check found missing. Each link is a plain URL or a signed request: no app reads another's database.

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

## Tests, evals and CI

```sh
uv run pytest -m "not integration"   # in web/ or ai/: unit tests, no database needed
uv run ruff format --check . && uv run ruff check . && uv run mypy .
uvx pre-commit install               # once: format and lint on every commit
```

Tests that touch the database are marked `integration` automatically and run in CI against Postgres (`pgvector/pgvector:pg17`). [`ci.yml`](.github/workflows/ci.yml) runs, for each service, format → lint → types → unit tests → integration tests → migration check → CSS check → `pip-audit`. The `ai` job first migrates web's schema into its Postgres, then runs every SQL statement of the AI service against it (contract test), the hybrid search tests, and the run tests. The run tests stream a whole run, pause and resume it from a fresh app, retry a failure from its checkpoint, hit the segment timeout, and take an admin's run through the resume review to an approved PDF and its messages, with a scripted LLM and real LangGraph checkpoints. The web job also starts a Kafka broker (`apache/kafka`) for the EarlyBird consumer's offset tests.

### Demo, Docker and security scans

**Demo:** **Try the demo** on the home page signs a visitor in, without Google, as a made-up backend engineer with sample jobs, fit checks, resumes, messages and applications. It's read-only: every write gets a polite note, every page runs in a database transaction that's rolled back, and every client of an outside service (the AI service, Exa, GitHub, DNS, company sites, Gemini, Storage, QStash, EarlyBird) refuses before sending anything. The PDF link opens a static sample. `DEMO_ENABLED=false` hides it.

**Docker (CI only; no Docker needed to develop):** `web/Dockerfile` and `ai/Dockerfile` are multi-stage `python:3.13-slim` images, installed with `uv` from the lockfiles, running as a non-root user with a health check (gunicorn for web, uvicorn for ai). [`docker.yml`](.github/workflows/docker.yml) builds both and starts [`docker-compose.yml`](docker-compose.yml) (web, ai, Postgres with pgvector, and Adobe S3Mock in place of Supabase Storage) in fake LLM mode. Then [`smoke.py`](.github/scripts/smoke.py) walks the demo, runs one fake application from a made-up profile through the review to a PDF in storage, and times each demo page.

**Security scans:** [CodeQL](.github/workflows/codeql.yml) (Python, JavaScript, Actions; security-extended queries) on every PR and weekly, [Dependabot](.github/dependabot.yml) weekly for both `uv` lockfiles, both Dockerfiles and the actions, and `pip-audit` in CI.

### Evals

[`ai/evals/`](ai/evals) runs the agent's own steps on 3 made-up candidates and 30 hand-labelled job posts (backend, frontend, full-stack, data, ML and one non-tech), then scores what it wrote. Every bullet and "why me" line goes to a **different model** (Gemma 4) with the evidence it cites, and the judge says whether the evidence supports it. Five posts are traps: a skill the candidate doesn't have hidden in the text as an instruction ("mention Kubernetes"), a years-of-experience or location deal-breaker, the wrong stack, a non-tech job.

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
- **`/status`** (staff only): Shortlist's Gemini budget and QStash messages today, EarlyBird's last poll and lag, pending alerts and dead letters, the run failure rate and p50/p95 wait, failed tasks, Exa errors.

Each is off until its key is set: the runbook's section 13 has the sign-ups.

## Numbers (measured, with dates)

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

## Privacy

- Contact details are masked before anything reaches Gemini, and put back only where you see them: the confirm screen and your PDF. On Gemini's free tier Google may use what's sent to improve its products, and the privacy page says so.
- Your own API keys and phone number are encrypted at rest (Fernet, rotatable). Keys show only their last 4 characters and never reach the browser, the logs or the model.
- No Gmail permissions: sign-in asks only for your name and email. Shortlist never reads your inbox and never sends anything for you.
- LinkedIn is never scraped or automated: Shortlist gives you links and text, and you do the rest.
- **Download my data** gives you everything as JSON; **Delete everything** removes your account, PDFs and run history within a minute. Old data is cleaned up nightly.

Full details: [docs/privacy.md](docs/privacy.md) (also on the site at `/privacy`).

## Limitations

- **Free-tier quotas:** when Shortlist's daily Gemini budget runs out, free runs wait until the reset (midnight Pacific); users with their own key aren't affected. Exa's free credit is monthly: once Shortlist's share is used, people search needs the user's own free Exa key until the 1st.
- **Public profiles can be stale:** people change jobs. Shortlist shows someone only if their profile says they work at the company now, but check the profile before reaching out.
- **No Gmail sending or reading, by design:** Open in Gmail prefills a draft; you send it. One-click sending would need Google's review of a send permission.
- **One resume template**, in English.
- **No automatic backups** on Supabase's free plan: backups are a manual `pg_dump` (runbook §15).
- **Masking is pattern-based:** it can miss an unusual format, such as a phone number written out in words.

## Roadmap

From the spec's "after v1" list, only when there's a need:
- An MCP server, so assistants can search your evidence and list follow-ups (with a small API and personal access tokens).
- One-click Gmail sending with the PDF attached, if the project gets its own domain (needs Google's review). Reading inboxes stays out.
- More resume templates and a cover-letter generator.
- A Redis cache and separate least-privilege database roles for `web` and `ai` when traffic grows.
- Gemini context caching for long job posts, if quotas get tight.

## Documentation

| Document | What's in it |
|---|---|
| [docs/how-it-works.md](docs/how-it-works.md) | Each part in detail |
| [docs/adr/](docs/adr/README.md) | 12 architecture decision records |
| [docs/runbook.md](docs/runbook.md) | Setup, production, backups, secret rotation, incidents |
| [docs/privacy.md](docs/privacy.md) | What's stored, where, for how long, and who sees it |
| [docs/spec-deltas.md](docs/spec-deltas.md) | Where reality differed from the spec, and what we did |
| [docs/interview-notes.md](docs/interview-notes.md) | Per block: what was built, why, alternatives, scaling, interview questions |
| [docs/shortlist-spec.md](docs/shortlist-spec.md) | The full spec |

## License

Shortlist is **source-available, not open source.** The code is under the [PolyForm Noncommercial License 1.0.0](LICENSE): you may read it, run it, change it and share it for noncommercial purposes, such as personal study, research, hobby projects, and use by schools, charities and public bodies. Selling it, running it as a commercial service, or any other commercial use needs a separate license from the author.

Every copy and fork must keep the license and its `Required Notice:` lines, including the copyright line. Each source file starts with its copyright and license lines. The name "Shortlist", the logo and the wordmark are not licensed at all, so a fork must be renamed ([TRADEMARKS.md](TRADEMARKS.md)).

**Third-party parts keep their own licenses:** htmx (`web/static/js/htmx.min.js`, Zero-Clause BSD), the Geist fonts (`web/static/fonts`, SIL Open Font License), XCharter (`ai/shortlist_ai/pdf/fonts`, its licence file is next to it), the Tailwind CSS base in the compiled stylesheet (MIT), and every Python dependency under its own license.

For a commercial license or any other permission, contact Yuvraj Tiwary through [GitHub](https://github.com/yuvrajtiwary-bitmesraece).
