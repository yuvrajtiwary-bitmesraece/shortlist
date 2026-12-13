# Interview notes

One entry per build block: what was built, why, the alternatives, what breaks first at 10× and 100× users, and three likely interview questions with answers.

---

## Block 0: accounts, environments and local toolchain (2026-12-06)

### What was built

- Local toolchain: `uv` and Python 3.13 (Vercel supports it, and every dependency ships wheels for it).
- The repo skeleton: `web/` and `ai/` folders, both pinned to Python 3.13 with `.python-version`.
- One `.env.example` per service, listing every setting with no real values. The real local `.env` files are gitignored.
- Generated dev secrets: the Django secret key, the JWT secret both services share, and a Fernet encryption key.
- A dev environment in the cloud: a Google Cloud project (sign-in + Gemini key), a Supabase project in Mumbai, a GitHub repo with secret scanning and push protection, and two Vercel projects in Mumbai.

### Why this design

- **Separate dev and prod accounts.** Gemini's free quota is per Google Cloud project, not per key, so evals and debugging on dev can never use up production's daily quota. Separate Supabase projects mean a bad migration or a test run never touches real users' data.
- **Secrets only in environment variables.** The repo is public. `.env.example` documents the settings; the real values live in local `.env` files (gitignored) and in Vercel's settings. Push protection is a second safety net if a key slips into a commit.
- **The web and AI services share two secrets.** The AI service has to verify tokens that the web service issues (`AI_JWT_SECRET`), and it has to decrypt each user's own Gemini key (`FIELD_ENCRYPTION_KEYS`). Everything else stays with the one service that needs it.
- **Developing against the dev Supabase database, not a local Postgres.** There's no Docker on the laptop. Using the real pooler from day one also surfaces serverless-only problems early, such as prepared statements breaking behind the transaction pooler.

### Alternatives considered

- **One Supabase project with a schema per environment.** It saves a free project slot, but dev and prod would share storage, backups and failures.
- **pip + venv instead of uv.** That works, but there's no cross-platform lockfile and it's slower. uv lockfiles give the laptop, CI and Vercel the same dependency versions.
- **A local Postgres in Docker.** Docker isn't allowed on the laptop, and it would hide pooler behaviour. Docker is still used in CI for the smoke test.

### What breaks first

- **10× users (about 50):** the shared Gemini quota. Flash-Lite allows about 500 requests a day per project, which is roughly 50 application runs a day for the whole app. That's why every user gets 2 trial runs and then brings their own free key.
- **100× users (about 500):** Supabase's 500 MB database (evidence embeddings take most of it) and Vercel Hobby's non-commercial rule. The answers are retention cleanup and, past that, a paid tier.

### Likely interview questions

1. **Why two Google accounts instead of one?**
   Gemini rate limits apply per Google Cloud project. Splitting dev and prod keeps evals and experiments from spending production's daily quota, and a leaked dev key can't touch prod. It's the same reason the databases are separate: a mistake in dev has a contained blast radius.

2. **How do you keep secrets out of a public repo?**
   The real values live only in gitignored `.env` files and in Vercel's environment settings. The repo holds `.env.example` with empty values. GitHub's secret scanning and push protection are on, so a commit that contains a known key format is blocked before it's pushed. The CI secrets hold dev values only.

3. **Why doesn't the laptop use Docker or a local Postgres?**
   Docker isn't an option on that machine, and testing against the real Supabase transaction pooler catches production-only issues early, such as the pooler not supporting prepared statements. Docker is still used in CI, where the compose smoke test proves the images work.

---

## Block 1: sign-in, two service skeletons, CI (2026-12-06)

### What was built

- **web (Django 6.1):**
  - settings split into `base`, `local`, `test` and `prod`;
  - Google-only sign-in with django-allauth: no passwords, no sign-up form, PKCE, basic scopes only;
  - a custom user model with UUID v7 ids;
  - an admin allowlist (`ADMIN_EMAILS`);
  - a strict Content Security Policy;
  - a `Server-Timing` header and `/healthz`;
  - `POST /ai/token`, which gives the browser a 10-minute token for the AI service.
- **ai (FastAPI):** settings, token checks on every request, CORS limited to the web site, `/health`, and a model-router stub with a scripted fake LLM.
- **CI:** for each service, format → lint → types → unit tests → integration tests on a real Postgres → migration check → compiled-CSS check → dependency audit. Plus a pre-commit config.

### Why this design

- **A custom user model from day one.** Django's user model is very hard to swap once tables reference it. Email is the identifier, and the id is a UUID v7: time-ordered, so inserts stay at the end of the index, and ids don't reveal how many users exist.
- **Sign-in starts with a POST, not a link.** It's CSRF-protected, so another site can't push you into a sign-in flow. PKCE protects the code exchange. Only `openid email profile` are requested, which need no Google review.
- **The browser talks to the AI service directly, with a short-lived token.** The run progress stream would otherwise tie up a web function for a minute. The token is minted by a CSRF-protected POST, kept only in memory, lives 10 minutes, and is scoped to "runs". Server-to-server calls use a separate "internal" scope, so a user token can't hit internal endpoints.
- **No database queries on anonymous pages.** allauth normally reads its `SocialApp` table to draw the Google button. A 15-line adapter builds it from settings instead. The unit tests block database access, so they prove this stays true.
- **Two database URLs.** The runtime uses the transaction pooler: many short serverless connections share a few real ones. Migrations need a real session for locks and `SET` statements, so `manage.py migrate` switches to the session pooler automatically.
- **CSS compiled with Tailwind's standalone binary and committed.** No Node.js anywhere. CI rebuilds it and fails if the committed file is stale.

### Alternatives considered

- **Building sign-in by hand with Authlib:** less code to start with, but allauth's flow (state, PKCE, account linking) is battle-tested.
- **Clerk or Auth0:** ruled out. Clerk's production mode needs an owned domain, and both put a third party in the sign-in path.
- **Proxying every AI call through Django:** simpler CORS, but each run would hold a web function open for up to 60 s and double the hops.
- **A cookie shared between the two services:** impossible here. Both run on `vercel.app`, which is a public suffix, so a cookie can't span the two subdomains.

### What breaks first

- **10× users:** nothing in this block. The session table grows (30-day sessions) and needs the retention cleanup planned in the spec.
- **100× users:** connection count. Each warm function keeps a connection for 60 s (`CONN_MAX_AGE`). The transaction pooler absorbs that, but Supabase's free pooler has a client limit, so watch it and lower `CONN_MAX_AGE` if needed.

### Likely interview questions

1. **Why is there a token endpoint instead of sending the session cookie to the AI service?**
   The two services live on different subdomains of `vercel.app`, a public suffix, so they can't share a cookie. Even if they could, I'd rather the AI service never see the session. The web service mints a 10-minute JWT scoped to "runs" for that user. The browser keeps it in memory and sends it as a bearer header. The AI service checks the signature, issuer, audience, expiry and scope. The minting endpoint is a POST behind Django's CSRF check, so another site can't get a token with your cookie.

2. **How do you know prepared statements are really off, and why does it matter?**
   Supabase's transaction pooler can send each statement to a different server connection. A statement prepared on one connection doesn't exist on the next, so you get "prepared statement does not exist" errors under load. In psycopg 3, `prepare_threshold=None` disables preparing. I read Django's Postgres backend to confirm it already defaults to `None`, set it explicitly anyway, and a test checks the runtime settings. LangGraph's docs suggest `0`, which in psycopg means "prepare everything": exactly wrong for a pooler.

3. **What does your CSP allow, and what did it cost you?**
   Scripts, styles, fonts and images come only from our own origin. `connect-src` adds the AI service, `form-action` adds accounts.google.com, and nothing can frame the site. The costs:
   - HTMX is vendored, not loaded from a CDN.
   - HTMX's own inline indicator styles and eval are turned off in its config.
   - The CSRF token goes in an `hx-headers` attribute instead of an inline script.
   - The sign-in form needed Google in `form-action`, because browsers apply that directive to the redirect after a form POST.

   A unit test fails if any page gets an inline `<script>`.

## Block 2: resume → evidence → hybrid search (2026-12-06)

### What was built

- **Upload (web):** a PDF of up to 3 MB and 5 pages, read with pypdf in a worker thread with a 15 s limit. The name, emails, phone numbers and links are swapped for `[NAME]`, `[EMAIL]`, `[PHONE]` and `[URL_n]` before anything leaves the web service. The phone number is stored encrypted (Fernet). The PDF and its raw text are dropped. The same file again skips the AI call, and there are at most 10 uploads a day.
- **Extraction (ai):** `POST /v1/profile/extract` calls Gemini Flash-Lite with a JSON schema at minimal thinking. A deterministic check flags any bullet that isn't word for word in the masked text.
- **Confirm screen (web):** one form plus three formsets, each with a spare blank entry, so it works without JavaScript. Hidden values are shown back to the owner. Saving archives the previous resume evidence and creates entries plus one evidence item per bullet, skills line, achievement and education entry.
- **Embeddings and search (ai):**
  - `POST /v1/embed` uses gemini-embedding-2 at 768 dimensions, in batches, writing each batch with one `UPDATE … FROM unnest(…)`.
  - `POST /v1/evidence/search` takes the vector top 20 and the full-text top 20 in one SQL query, fuses them with reciprocal rank fusion (k = 60) in Python, and runs all queries concurrently.
- **GitHub import (web):** one GraphQL request returns merged PRs (ranked by repo stars) and owned repos (with their languages). Re-importing archives what changed.
- **Hardening:**
  - a migration revokes Supabase's `anon` and `authenticated` roles from every table, now and in future (default privileges);
  - database rate-limit counters (one atomic UPSERT);
  - a CI contract test runs every AI-service SQL statement against web's migrated schema.

### Why this design

- **Mask before the AI, unmask only for the owner.** The model sees `[URL_2]`, never the link. The web service keeps the token → URL map, so the confirm screen and, later, the PDF can put real values back. Text typed on the confirm screen is masked again before it's stored, because evidence snippets go to the model in later steps.
- **Verbatim is checked, not trusted.** The prompt says "copy bullets verbatim", and a plain string comparison (ignoring case, spacing, line wraps and quote styles) checks it. Lines that fail are shown to the user as "not word for word". This is the first guard of "nothing invented".
- **Saving never waits on the AI.** Embedding happens when the done page loads, with a retry button. Evidence without a vector is still found by full-text search. Lines that didn't change copy their old vector (one `UPDATE … = (subquery)`), which matters with a free embedding quota of about 1,000 requests a day.
- **Fusion by rank, not score.** Cosine distance and `ts_rank_cd` aren't on the same scale, so adding them is meaningless. RRF only uses positions: an item ranked high in both lists wins, and an item found by only one list still counts.
- **The SQL lives in one module.** Django owns the schema. The AI service touches four statements, and CI runs every one of them against a freshly migrated database, so a column rename fails CI, not production.

### Alternatives considered

- **Sending the raw resume to the model and asking it to ignore personal data:** rejected. A rule enforced by code beats one enforced by a prompt.
- **A dedicated vector database (Pinecone, Qdrant):** an extra service, extra keys, and a second place to scope by user. pgvector keeps the evidence, its vector and its tsvector in one row and one transaction.
- **Python-side cosine over all of a user's evidence:** fine at 100 items, but it pulls every vector over the network on every search, and it wouldn't use the HNSW index.
- **The REST API for GitHub:** about 12 requests per import (a search call, then a languages call per repo). GraphQL needs one.
- **Django formsets with JavaScript "add row" buttons:** more moving parts. One spare blank form per section covers the common case.

### What breaks first

- **10× users:**
  - The Gemini free tier, not the database. Each upload is one extraction call and each confirm about one embedding call. That's fine at 10× (the daily caps reset at midnight Pacific), but a busy hour can hit the per-minute limit. The retry-then-fallback policy absorbs short bursts.
  - The 10 uploads/day limit protects the quota from one user.
- **100× users:**
  - **Daily embedding quota:** about 1,000 requests a day. App-wide budget accounting (`llm_usage_daily`, Block 9) and copying vectors for unchanged lines are the levers.
  - **Filtered HNSW:** with many users, an HNSW scan filtered by user returns too few rows. Iterative scans (pgvector 0.8) handle it. Beyond that: partial indexes, or partition by user.
    - What CI's `EXPLAIN` showed: with few rows per user, Postgres skips HNSW and uses the `user_id` btree plus an exact sort. That's exact, and cheap at a few hundred items per user. HNSW only helps once a single user's item count is large, and the planner switches on its own. The join back for the text hash-joined the whole (tiny) table. Read the plan on real data before tuning.
  - **Synchronous upload:** it holds a web function for up to about 20 s, so a queue would be next.

### Likely interview questions

1. **How do you stop the model from inventing things at the very first step?**
   Three layers:
   - The prompt asks for verbatim bullets, dates exactly as written, and null for anything unknown.
   - The schema leaves no room for prose: lists of strings, nullable fields.
   - Code checks the output: every extracted bullet must appear word for word in the masked resume text, ignoring case, spacing, line wraps and curly quotes. Anything that fails is flagged on the confirm screen, and the user's edited lines become the evidence, not the model's.

   The model never sees contact details: they're replaced with tokens before the call. Later steps can only cite evidence ids.

2. **Walk me through your hybrid search query.**
   One SQL statement with two CTEs:
   - **Vector CTE:** the user's 20 nearest active items by cosine distance (`<=>`, HNSW index), numbered by distance.
   - **Full-text CTE:** the 20 best `ts_rank_cd` matches for `websearch_to_tsquery('english', …)`, using the GIN index on a generated `tsvector`.

   I union the ids and join back for the text, with both ranks. Python then applies reciprocal rank fusion: score = 1/(60 + vector rank) + 1/(60 + text rank), and returns the top 3.

   Two details I found by testing:
   - `websearch_to_tsquery` ANDs every word, so I rewrite a requirement into `word or word …` first.
   - A user filter on an HNSW scan can return fewer than 20 rows, so each search turns on pgvector's iterative scan.

3. **The embedding API takes a list. Why do you wrap each text separately?**
   With gemini-embedding-2, a list of plain strings is treated as one multi-part input and comes back as **one** aggregated vector. Every bullet would get the same embedding, and search would silently return garbage. Each text therefore goes in its own `Content`. The embedder also refuses any reply whose vector count doesn't match the input count, and a unit test pins the request shape. The same verification turned up two other surprises:
   - the model has no `task_type`; it uses query/document text prefixes instead;
   - the SDK's retries ignore the server's retry delay.

## Block 3: jobs, parsing, deal-breakers and the fit check agent (2026-12-06)

### What was built

- **Adding a job (web):** pasted text (≤ 12,000 characters) or a link.
  - Greenhouse, Lever and Ashby links go through their public JSON APIs.
  - Other links are fetched by an SSRF-safe client: HTTPS on port 443 only; every DNS answer must be public; the connection is pinned to the checked IP; at most 2 redirects, each re-checked; 8 s and 2 MB caps.
  - LinkedIn and Naukri links are never fetched: the user is asked to paste the text.
  - The same text pasted twice by one user is one job (a SHA-256 of the tidied text, unique per owner).
- **Parsing (ai):** `POST /v1/jobs/parse` asks Gemini for EarlyBird's fields (seniority, role category, must-haves ≤ 12, nice-to-haves ≤ 8, …). The parse is cached on the job. The same call returns this user's deal-breakers, worked out in code from their profile: years, seniority, onsite city, degree. The job page loads it with HTMX after the page renders. A new parse counts against 10 per user per day; a failed one doesn't.
- **The agent, part 1 (ai, LangGraph):** `load_context → parse_job (only if needed) → retrieve_evidence → fit_check → knockout_gate`.
  - `retrieve_evidence` embeds every requirement in one batch and runs the hybrid searches concurrently.
  - `fit_check` gets the requirements and short evidence ids (`e1`, `e2`, …). Code maps the ids back, drops unknown ones, turns uncited "proven" into "missing", and computes the score: must proven 1, partial 0.5, nice-to-haves at half weight, and a `block` deal-breaker caps it at 40.
  - `knockout_gate` pauses with `interrupt()` and resumes with `Command(resume=…)` in a new request, from the Postgres checkpoint.
- **Runs:** `runs`, `run_events` and `fit_reports` tables (Django owns them; the AI service writes them).
  - A partial unique index allows one `queued`/`running` run per user.
  - `POST /v1/runs` and `/v1/runs/{id}/resume` stream SSE: a `run` event first, then every timeline event (the SSE id is the event's `seq`), then `end`. A keep-alive comment goes out every 10 s.
  - Timeouts: 45 s per LLM call, 150 s per segment.
  - A failed run retries from its last checkpoint.
- **Job page (web):** `run.js` gets a 10-minute token, streams with `fetch` + `TextDecoderStream`, and renders the timeline, the question and errors (text only, never HTML). If streaming fails, it switches to HTMX polling of `/runs/<id>/events?after=<seq>`. The polling reply appends to the timeline and re-arms the poller with out-of-band swaps, and stops it with an `HX-Trigger` event. The fit report is a server-rendered partial: each requirement shows its status and the evidence it cites.
- **Deploy:** the ai build hook runs `python -m shortlist_ai.setup_db` (checkpoint tables, then revoke Supabase's API roles on them). `--check` round-trips a checkpoint through the transaction pooler.

### Why this design

- **Code decides; the model only marks.** The model says proven/partial/missing and cites ids. Code owns the score, the cap, the deal-breakers and the id validation. A model can't inflate a score, and it can't cite evidence that isn't in this user's search results.
- **Parse once, judge per user.** A job's requirements don't depend on who reads them, so the parse is cached on the job (EarlyBird jobs will be shared). Deal-breakers depend on the user's profile, so they're computed fresh on every call, in code, at no LLM cost.
- **Write the fit report before the gate.** On resume, LangGraph re-runs the interrupted node from its start. Anything with side effects belongs in the node before `interrupt()`. Saving the report in `fit_check` means a "No" (or a dropped connection at the question) still leaves the report on the page.
- **Every event goes to the database first, then the stream.** The SSE stream is a convenience. `run_events` is the record, so a reload, a dropped stream or a background run all show the same timeline through polling.
- **The browser talks to the AI service directly** with a short-lived JWT. The web function isn't tied up proxying a stream for up to 150 s, and the AI service checks the token's user against the run's owner on every call.
- **Pin the IP, not just the check.** Checking a hostname and then letting the HTTP client resolve it again is a time-of-check/time-of-use gap (DNS rebinding). The custom network backend connects to the address that passed the check, and TLS still verifies the hostname.

### Alternatives considered

- **Proxying the SSE stream through Django:** one origin, no CORS, but a web function is held for the whole segment, and Django's sync views don't stream well on serverless.
- **`EventSource`:** simpler on the client, but it can't send `POST` or an `Authorization` header, so the token would go in the URL (and into logs).
- **Celery or a queue for interactive runs:** more infrastructure for a run that is short and user-attended. Background runs (Block 10) will use QStash.
- **LangGraph's `from_conn_string` checkpointer:** it prepares every statement (`prepare_threshold=0`), which Supabase's transaction pooler can't hold. The saver uses the service's own pool instead.
- **An LLM-computed score:** not reproducible, not explainable, and easy to talk up. The formula is four lines and is shown on the page.
- **Readability-style extraction for ATS HTML:** the API already returns only job text, so a small lxml converter that keeps bullets is more faithful.

### What breaks first

- **10× users:**
  - Gemini's per-minute limit during busy minutes: each new job is 1 parse call and each run is 1 fit call (plus 1 embedding call). The retry-then-fallback policy absorbs short bursts.
  - Until Block 9 there's no app-wide daily budget and no trial accounting, so a few heavy users can use up the free daily quota. Block 9's budget table and the 2-run trial close that.
- **100× users:**
  - **Concurrent runs:** each active stream holds a Vercel function and a database connection for up to 150 s. The pool and Supabase's connection limit (the transaction pooler helps) come before CPU. `APP_MAX_CONCURRENT_RUNS` (Block 9) caps it.
  - **Checkpoint tables grow** with every run (several checkpoints per run, with blobs). They need a retention job that deletes threads of finished runs after some days.
  - **`run_events` polling** at 1.5 s per open tab is cheap per request but adds up. It's only a fallback; if it became common, a longer interval or an ETag/`after` short-circuit would come first.

### Likely interview questions

1. **How does pause and resume work across serverless invocations?**
   The graph runs with a Postgres checkpointer and `thread_id = run_id`. When `knockout_gate` calls `interrupt()`, LangGraph saves the state (with `durability="sync"`, before the stream says "paused") and the segment ends. The run is marked `awaiting_input`, and the question is stored as a `run_events` row. The "Yes" goes to `POST /v1/runs/{id}/resume`, which may land on a different function instance. That instance builds the graph, loads the checkpoint by thread id, and calls `astream(Command(resume="yes"))`. LangGraph re-runs the gate node from its start, and this time `interrupt()` returns "yes". Because of that re-run, the gate does nothing before `interrupt()` except compute the question. CI tests this with a brand-new app instance for the resume.

2. **How do you stop the fit check from claiming evidence the user doesn't have?**
   The model never sees evidence it could cite wrongly by accident:
   - it gets only this user's top search results per requirement, under short ids;
   - code maps ids back and drops any id it didn't hand out;
   - "proven" or "partial" with no valid citation is turned into "missing" with a note;
   - the score is computed from those checked marks, and a `block` deal-breaker caps it at 40.

   On the page, every "proven" shows the evidence text it rests on, filtered to the user's own evidence, so the user can see why.

3. **Your server fetches arbitrary URLs. How is that not an SSRF hole?**
   - Only `https` on port 443, with no `user:pass@`.
   - Every A/AAAA answer must be globally routable. That blocks private, loopback, link-local (cloud metadata), carrier-grade NAT, multicast, and IPv4 hidden inside IPv6 (mapped, 6to4, Teredo).
   - The connection goes to the IP that passed the check (a custom httpcore backend), so a DNS answer that changes between check and connect can't redirect it. TLS still verifies the certificate against the hostname.
   - Redirects are followed by hand, at most two, each re-checked.
   - There's an 8 s deadline and a byte cap on what's read.
   - LinkedIn and Naukri are never fetched at all; that's their terms, not a technical limit.

## Block 4: the tailored resume, review and one-page PDF (2026-12-06)

### What was built

- **The agent, part 2 (ai):** after the knockout gate, `draft_resume → verify_claims → critic`, looping back to the drafter at most twice, then `prepare_review → human_review ⇄ apply_review → render_pdf → finalize`.
  - `draft_resume`: the model sees the user's entries (`x1`, `x2`, …) and their own lines (`e1`, `e2`, …). It returns which entries and lines to use, the wording (or null to keep the original) and a skills list. Code copies org names, titles and dates, and drops any line that isn't from its own entry.
  - `verify_claims`: deterministic checks first (every line cites evidence; every number and every tech term in it is in what it cites, any spelling from a 118-term alias list; every skill is in the user's skills or evidence). Then one batched model check, only for reworded lines that passed.
  - `critic` (code): coverage of proven must-haves (target 0.9), the bullet budget, action verbs, no first person, no near-duplicates. Its findings and the failed checks go back to the drafter as specific feedback.
  - After the loop, anything still unsupported goes back to the user's original line, with a note saying why.
- **Review (web):** the run pauses with a `review` interrupt. The review screen shows each line with the changed words marked, the user's own evidence under it, and keep / original / edit / remove. Edits are re-checked by the AI service. An edit naming a number or tool the evidence lacks pauses the run again, and goes through only with an explicit "keep anyway".
- **PDF (ai):** Typst in-process with its built-in OFL font, A4, one column. Over one page → drop the two lowest-ranked lines and re-render, at most 3 times. Contact details are put back only here, from the profile (the phone decrypted with the shared Fernet keys). The PDF is uploaded to a private Supabase bucket over the S3 API with a hand-signed SigV4 PUT. The job is marked `prepared`.
- **Links (web):** **Download PDF** and the public `/r/<token>` both answer with a 302 to a 60-second presigned URL, signed by hand. The share link sends `noindex`, `no-store` and `no-referrer`, and **Revoke link** turns it off for good.
- **Gate:** `TAILORING_ADMINS_ONLY` until trials exist (Block 9): only `ADMIN_EMAILS` accounts go past the fit check.

### Why this design

- **The model picks and words; it never invents structure.** Every line starts from one of the user's own lines (`source`), so "replace with the original" is always possible, and the review can always show a before and after. Org names, titles and dates never pass through the model.
- **Deterministic checks before the model check.** Numbers and tool names are where invented claims hide, and they're cheap to check exactly. The model check then only has to judge meaning ("led" vs "worked on"), and only for lines that changed, so most runs make one small call or none.
- **The server enforces the "keep anyway?" confirmation.** The warning isn't just a browser dialog: the AI service re-checks every edit and pauses again until the answer carries `confirm_unproven`.
- **Side effects outside the interrupting node.** `human_review` only asks; `apply_review` applies; `render_pdf` uploads and approves. On resume LangGraph re-runs the interrupted node from its start, so nothing happens twice. The draft is an upsert on `run_id`, and approving keeps an existing share token, so a retried segment is safe too.
- **No lasting links to a PDF.** The bucket is private, the S3 keys never leave the servers, and every link is minted after a check (owner, or share still on) and dies in 60 seconds. Revoking takes effect at once.
- **SigV4 by hand instead of boto3.** Two operations don't justify tens of MB in each serverless function. Matching AWS's published example signatures exactly is a strong test of a signer.

### Alternatives considered

- **Letting the model write bullets freely and fact-checking after:** more fluent, but every bullet becomes a claim to disprove, and the review couldn't show what changed from the original.
- **An LLM check of every bullet:** simpler, but it costs tokens on lines that are word for word the user's own, and on lines that already failed a deterministic check.
- **HTML → PDF (WeasyPrint, a headless browser):** heavier native dependencies or a whole browser in a serverless function. Typst compiles in-process in milliseconds.
- **Public bucket with unguessable paths:** simpler, but a leaked link works forever and can't be revoked.
- **Client-only review state:** the review choices and warnings are stored in the run's interrupt payload, so a reload (or another device) shows the same review with the same choices.

### What breaks first

- **10× users:**
  - Gemini calls per run go up: about 4 (parse, fit, draft, verify), and up to 6 with two redrafts. The free per-minute limit is hit sooner; Block 9's budget and concurrency cap are the fix.
  - The first PDF in a cold function takes about 0.7 s (loading typst); warm renders take about 12 ms. Fine at this scale.
- **100× users:**
  - **Storage:** about 30 KB per PDF, but one per run. The free 1 GB fills after ~30,000 runs; old drafts' and superseded versions' PDFs need a retention rule.
  - **Function size and cold starts:** typst is a 28 MB native module in the ai function, alongside LangGraph. Splitting PDF rendering into its own function would keep the run function's cold start down.
  - **Review payloads in checkpoints:** each pause stores the draft in the checkpoint and in `resume_versions`. The checkpoint retention job (Block 3's note) matters more now.

### Likely interview questions

1. **How do you guarantee the tailored resume doesn't invent anything?**
   - Structure: every line must start from one of the user's own lines in the same entry; org names, titles and dates are copied by code.
   - Exact checks: every number (with units: 2k = 2,000; 35 ≠ 35x) and every tech term (with aliases: Postgres = PostgreSQL) must appear in the evidence that line cites.
   - Meaning check: one batched model call asks whether the cited evidence supports each reworded line, and names the unsupported phrase. No answer counts as unsupported.
   - Loop and fallback: failures go back to the drafter as specific feedback, at most twice. Anything still unsupported reverts to the user's original line.
   - The user sees every change marked, with its evidence, and their own edits get the same checks.

2. **The run pauses for a human review that might take an hour. How does that work on serverless?**
   The `review` interrupt saves the graph state in Postgres (checkpointer, `thread_id = run_id`) and the segment ends; no function waits. The draft is also saved in `resume_versions`, so the web service can render the review without the AI service. "Approve" posts the choices to `/v1/runs/{id}/resume`; any instance loads the checkpoint and resumes with `Command(resume=choices)`. If an edit needs confirming, the graph loops back to `human_review` and pauses again, with the warnings and the user's choices in the payload so the screen comes back as they left it.

3. **How is the share link secure if anyone with it can open the PDF?**
   - The token is 128 random bits (22 URL-safe characters), so it can't be guessed.
   - `/r/<token>` checks that sharing is on, every time, then redirects to a presigned URL that expires in 60 seconds. A copied storage URL dies quickly; revoking stops the share link at once.
   - `X-Robots-Tag: noindex, nofollow` keeps it out of search engines; `no-store` and `no-referrer` keep the signed URL out of caches and other sites' logs.
   - The bucket is private, and the S3 keys (which bypass row-level security) exist only on the two servers.

## Block 5: messages, settings and application answers (2026-12-07)

### What was built

- **Messages after approval (ai):** a new `draft_outreach` node after `render_pdf` fills the user's templates in code: a LinkedIn connection note, a referral request and a cold email. `finalize` writes them to `outreach_drafts`, replacing the run's old ones in one transaction.
  - Connection note: at most 200 characters (300 with Premium). Shortened in the spec's order (location, brief, role), then the resume link, then the brief entirely, then cut at a word. The card says what was left out.
  - Referral request: drops "(Job ID: …)" when the post has none.
  - Cold email: subject plus a body of at most 120 words, with a one-line "why me" from the model (≤ 25 words, citing proven must-haves only). The line goes in only if it passes the same number and tool checks as resume bullets; otherwise the email goes without it.
  - `{first_name}` is "there" until referrers exist (Block 6).
- **Settings (web):** the one-line brief (written from the profile when empty), LinkedIn Premium, and the five templates with live counters. Unknown placeholders are refused with the list of allowed ones. Only changed templates are stored.
- **Messages card (web):** each draft in an editable box with a counter and a Copy button (toast). The email has **Open in Gmail** (a compose link kept under 2,000 characters, recomputed as the user edits) and, on phones, Copy and `mailto:`.
- **Application answers:** the user pastes up to 5 questions. Web calls `/v1/answers`; the AI service runs one hybrid search per question and one model call for all of them. Each answer (within the question's stated limit, else ≤ 80 words) must cite evidence and pass the deterministic checks (the post's facts count only when it cites the post); "why us" questions are answered by linking the post to the user's work; otherwise the question is flagged: "You haven't shown this anywhere — answer yourself or add a note to your profile."

### Why this design

- **Templates in code, the model only where it adds something.** Notes and requests are fixed shapes with a few values; code fills them exactly, for free, and can't invent anything. The model writes only the one sentence that needs judgment ("why me") and the answers.
- **The same checks for every model sentence.** The "why me" line and each answer go through the claim checks the resume uses. A model sentence that adds a number or tool the evidence doesn't have is dropped, not shown with a warning: these are messages the user may paste without rereading.
- **Fail-soft where it's optional.** A failed "why me" call leaves the email without that line and the run still completes. Answers are a separate request, so a failure there never touches the run.
- **Placeholders by regex, not `str.format`.** A template is user input. `str.format` would let `{company.__class__}` reach into Python objects; a regex over known names can only substitute strings.
- **Store the difference from the defaults.** If the defaults improve, everyone who didn't edit a template gets the better one.

### Alternatives considered

- **Letting the model write whole messages:** more varied, but every message becomes a claim to check, the length rules become a retry loop, and each one costs a call.
- **Saving edits to drafts:** another endpoint, and a re-run's new drafts would conflict with saved edits. Editing in place and copying covers the use; the templates are what persist.
- **Answers inside the run:** the questions come from the application form later, so the run would have to pause for them or guess them.
- **Gmail API to create drafts:** needs a sensitive OAuth scope and Google's verification, which the free `*.vercel.app` domain rules out. A compose link does the same job with no permissions.

### What breaks first

- **10× users:** one more model call per approved resume ("why me"), and up to 10 answer requests per user per day. Answers are the likelier hot spot: one call per request, but with up to 5 questions of context. The per-user daily limit holds until Block 9's app-wide budget.
- **100× users:**
  - `outreach_drafts` grows by three rows per approved run plus every answer. Small rows, but they need a retention rule with the run data.
  - Template edge cases: users will write templates the tidy-up rules don't expect (labels in other languages, unusual punctuation). The fix is more test cases from real templates, not more rules.
  - Gmail's link limit: long emails get cut more often as users write longer templates. A "Copy email" flow is already there; a recipient field (Block 7) makes the link longer still.

### Likely interview questions

1. **How do you keep a LinkedIn note under 200 characters without making it read badly?**
   The note is built in code from a template, then shortened step by step in a fixed order: the location phrase goes ("in Pune"), the brief is cut by whole parts (" | ") and then by words, then the role ("a role at Acme"), then the resume link, then the brief entirely. Only if all that fails is the text cut at a word with "…". Each step is recorded, so the page tells the user what was left out. Missing values take their phrase with them, so an empty company gives "the Backend Engineer role", not "'s Backend Engineer role".

2. **The "why me" line comes from an LLM. How do you stop it from bragging about things the user never did?**
   It only sees proven must-haves and the evidence that proves them, under short ids, with no contact details. It must cite that evidence. Then code checks the line: every number and every tech term must appear in the cited evidence, it must be at most 25 words, and it can't use clichés or emojis. If any check fails, the line is left out and the email still works without it. A failed model call is treated the same way.

3. **Why build a Gmail link instead of sending email for the user?**
   Two reasons. Product: the spec's rule is that nothing is sent on the user's behalf; they press Send. Platform: sending or drafting through the Gmail API needs a sensitive OAuth scope, Google's app verification and a verified domain, which a free `*.vercel.app` site can't get. The compose URL (`mail.google.com/mail/?view=cm&fs=1&su=…&body=…`) needs no permissions. Its catch is length: the URL must stay under about 2,000 characters, so the body is cut at a word when needed, and the page says so.

## Block 6: keys and people who could refer you (2026-12-07)

> **Update 2026-12-08:** People Data Labs was removed. It refuses personal and college email addresses at sign-up, so students couldn't get a key. People search runs on Exa (Shortlist's key, then the user's own); the saved PDL keys, its credit counts and its columns were deleted. The notes below describe Block 6 as it was built.

### What was built

- **Keys (web, `keys/`):** users' own API keys, encrypted at rest with MultiFernet (`FIELD_ENCRYPTION_KEYS`), stored with their last 4 characters for display. `security_events` logs each key added or removed. `provider_usage` counts credits per user, provider and month. A `rotate_encryption` command re-encrypts every key and phone number after a key change.
- **Guided key screen `/keys/pdl`:** the spec's 4 steps: open PDL, screenshots of where the key is (placeholders until Yuvraj records them), a password-type paste box with light checks, and an instant test that costs no credits (PDL's free company cleaner). Notes and a "Stuck?" FAQ say what's free, what goes where and how to delete the key. Settings lists the user's keys by their last 4 characters.
- **PDL client (web, `referrers/pdl.py`):** the key in a header, never a URL; 8-second timeouts; 401/403 → key marked invalid; 402 → credits used up; 429 → wait 2 seconds and retry once, then "Try again in a minute". Searches ask PDL for only the 12 fields Shortlist uses (`data_include`), so emails and phones never arrive.
- **The cascade (`query.py`, `cascade.py`):** every query filters on the company's website (from PDL's company cleaner, saved on the job), verified in the last 180 days, with a LinkedIn URL, and excludes everyone shown before for this job. Steps: alumni (≤ 3) → 3+ years in the same role → same role → HR in the job's city → longest at the company. Each step asks for exactly the empty slots, and never more than the credits left. A relaxed pass (one query, verified within a year) runs only if slots are still empty.
- **Ranking and reasons (`ranking.py`):** group order, then longest at the company, then most recently verified; senior levels and recruiters first where the spec prefers them. Every reason tag comes from a field of the PDL record.
- **The card (job page):** sample people without a key; "Uses up to 5 credits. You have N left this month." before the first search; then each person with reasons, **Open LinkedIn ↗**, **Copy note**, **Request sent**, **Accepted** (then **Copy referral request**) and **Left the company** (then **Replace (1 credit)**). **Refresh** asks first. Free LinkedIn search links (alumni, the role, recruiters) are always there.
- **Per-person notes (ai `POST /v1/outreach/people`):** the Block 5 templates with the person's first name. Web sends only an id and a first name per person, stores the notes with `candidate_id`, and asks again when the user's templates, brief, resume or the job change (a fingerprint in `meta.basis`).

### Why this design

- **The user's own key, and the credits shown before they're spent.** PDL's free plan is 100 people a month per account. Shortlist can't pay for everyone, and the user should see exactly what a click costs.
- **Size = empty slots, every step.** PDL charges per person returned. Asking for exactly what's missing means a search can never spend more than 5, and an empty step costs nothing. That's also why the "longest at the company" step uses tenure tiers instead of over-fetching and sorting.
- **Rank in code, not in the query.** PDL returns results by profile completeness and turns off custom scoring, so a `should` clause can't pull managers to the top. The cascade decides *who* is fetched; code decides the order.
- **Minimal data.** Only what the card shows is stored (no education list, no location, no contact fields), and PDL is asked for only those fields. LinkedIn links are rebuilt only from real `linkedin.com/in/` paths, because PDL data is outside input.
- **Notes in the AI service, called from web.** The template and shortening rules exist in one place (Block 5). The call sends a first name and an id, nothing else about the person.
- **An advisory lock per (user, job).** A double click can't run two searches and spend 10 credits. The transaction-level lock works through Supabase's transaction pooler, where session locks wouldn't.

### Alternatives considered

- **PDL's SQL syntax** instead of Elasticsearch JSON: easier to read, but building SQL strings from user-provided values invites injection bugs. JSON clauses are plain data.
- **Running the whole cascade again at 365 days:** closer to the spec's wording, but up to 12+ searches against a documented limit of about 10 a minute. One broad query sorted into buckets in code does the same job.
- **Writing notes in web:** a second copy of the template rules that would drift from the AI service's.
- **Saving PDL's whole record:** convenient for later features, but it's personal data the card doesn't need, kept on a free database.

### What breaks first

- **10× users:** PDL's rate limit is per key, so users don't compete with each other. The search transaction holds a database connection for a few seconds while PDL answers; with many users searching at once, that pressure lands on Supabase's pooler. Moving the search into a background task (QStash, Block 8) frees the request.
- **100× users:**
  - `referrer_candidates` grows by 5 rows per search plus every replacement; the 30-day retention for `shown`/`left` rows (Block 13's maintenance task) keeps it bounded.
  - Company matching: a cleaner lookup by name can pick the wrong company for common names ("Zeta"). The card shows the matched website; a fix is to look up by the job URL's domain when it's the company's own site, or let the user correct the domain.
  - Stale data: PDL records lag real job changes, hence **Left the company** and **Replace**. More users means more reports of people who moved; those could feed back as an exclusion list.

### Likely interview questions

1. **How do you guarantee a search never spends more than 5 credits?**
   Three layers. Each cascade step asks PDL for `size` = the slots still empty (and never more than the credits PDL says are left), and PDL charges only per person returned. Everyone already shown for this job goes in `must_not`, so nobody is paid for twice. And a Postgres advisory lock per user and job stops two searches running at once. Tests check the exact `size` of every step and the total.

2. **The free plan returns no emails. What does PDL actually give you, and what do you store?**
   We ask for 12 fields with `data_include`: id, name, title, role, sub-role, levels, company website, start date, last verified date, LinkedIn URL, school names and locality. We store less than that: name, title, levels, role, website, two dates, an alumni flag, the LinkedIn URL, the bucket and the reason tags. School names and locality are used for ranking and dropped. The LinkedIn URL is kept only if it parses as a real `linkedin.com/in/` profile.

3. **How is a user's API key protected?**
   - It's encrypted at rest with Fernet (MultiFernet, so keys can be rotated with a command), and only its last 4 characters are ever shown.
   - It's decrypted only in the request that calls PDL, and sent only in PDL's `X-Api-Key` header, never in a URL, so it can't end up in access logs.
   - Error messages and logs carry status codes and error types, never the key; the paste box is a password field that's never filled back in.
   - Every query is scoped to the signed-in user, adding and removing a key is logged in `security_events`, and Supabase's API roles have no access to the table.

## Block 7: work emails with Hunter (2026-12-07)

> **Update 2026-12-08:** Hunter was removed for the same reason as PDL. Work emails now come from public pages with no key (see how-it-works). Addresses Hunter found were kept as likely or inbox addresses. The notes below describe Block 7 as it was built.

### What was built

- **`/keys/hunter`:** the same guided 4-step screen as PDL. The instant test calls Hunter's free account endpoint and shows the credits left. The key is stored like PDL's: encrypted, last 4 characters shown, sent only in Hunter's `X-API-KEY` header.
- **Hunter client (web, `emails/hunter.py`):**
  - Email Finder, Domain Search (HR, named people only), Email Verifier and the account check.
  - Error codes: 401 marks the key invalid; 403 is Hunter's rate limit, so it waits and retries once; 429 means credits used up; 451 means the person asked not to be shared.
  - Addresses from Hunter are validated before they go near a Gmail link.
- **`email_contacts`:** one row per address per job. It holds the person (a referrer, or nobody for HR), their name and position, Hunter's confidence, and a verification status.
- **On each person on the referrers card:**
  - **Find email (1 credit if found · N left)** shows the address, how sure Hunter is, **Copy address** and **Check address (½ credit)**.
  - Then **Email to <first name>** has subject and body, **Open in Gmail** addressed to them, **Copy email**, and on phones **Open in mail app**.
- **Email HR card:** **Find HR emails** (up to 3 credits) lists up to 3 HR people, most likely address first, each with their own email.
- **Per-person cold emails (AI service):**
  - `POST /v1/outreach/people` takes `kinds` per person, so the same call writes notes, referral requests and cold emails.
  - The job's model-written "why me" line is now kept with the job's cold email and reused, so a person's email costs no model call.
- **Credits:** after every paid call, the free account call says what's really left. If Hunter can't be asked, the count falls back to 50 minus our own count (lookups, plus half a credit per check).

### Why this design

- **Found results are kept; "not found" isn't.** A found address is paid for, so asking again must be free. A miss costs nothing, and Hunter's data grows, so trying again later should stay possible.
- **Ask Hunter what's left instead of counting.** Hunter's docs disagree on what Domain Search costs (per email or per search), and the user may spend credits outside Shortlist. The account call is free and authoritative, so we use it after every spend. Our own count is only the fallback.
- **`type=personal` for HR.** Generic addresses (careers@) have no name, and the email greets a person by name. Named HR people also get read more often than a shared inbox.
- **The address never goes to the AI service.** It only needs a first name to fill the greeting. Web puts the address into the Gmail link itself.
- **One shared partial, two cards.** A found address looks the same on a referrer and on an HR person: one template and one context builder (`emails/cards.py`). Its Check button posts which card to re-render.

### Alternatives considered

- **Sending the email from Shortlist** (Gmail API, SMTP): out of scope by design. It needs Google's review of the send permission, an owned domain, and would put Shortlist between the user and their inbox. "Open in Gmail" keeps the user in control and needs no scopes.
- **Showing Hunter's generic addresses too:** more results, but no name to greet, and they're often unread. Left out; the user can still find addresses on the company's site.
- **Calling the AI service in the same request as Hunter:** simpler, but it makes the click slower and turns an AI failure into a lookup failure. The card asks for the email in a follow-up request, like the notes, and never loops.
- **Writing the person's email in web by swapping "Hi there" for "Hi Meera":** quick, but it breaks as soon as a user's template doesn't start that way. The templates stay in one service.

### What breaks first

- **10× users:** Hunter's limits are per key (15 requests a second for the finder), so users don't compete with each other. The extra account call after each spend doubles Hunter traffic, which is still tiny.
- **100× users:**
  - `email_contacts` is personal data about third parties with no retention rule in the spec. It should get one in Block 13 (for example, delete with the job, or after 90 days untouched).
  - The template fingerprint now covers four templates and the profile's links. Any edit marks every person's messages stale, which means one AI call per job card the next time it's opened. That's fine for templates, but a heavy user with many jobs would rather rewrite only on demand.

### Likely interview questions

1. **Hunter's docs contradict themselves on what Domain Search costs. How do you show an honest cost?**
   Show the worst case before the click ("up to 3 credits, 1 per email found"), never ask for more than the credits left, and after the call ask Hunter's free account endpoint what's really left. The number on the card is then Hunter's own, whatever the true pricing is. Yuvraj's first real search settles which reading is right, and it's in the runbook as a thing to report.

2. **What's different about Hunter's error codes, and why does it matter?**
   Hunter uses 403 for its rate limit and 429 for the monthly usage limit, the reverse of PDL and of the usual convention. Treating 429 as "busy, retry" would retry a request that can't succeed and tell the user to wait a minute when their credits are gone for the month. So each client maps its own codes into the same small set of outcomes (invalid key, out of credits, busy, unavailable), and the rest of the app only sees those.

3. **How does Open in Gmail stay safe with data from a third party?**
   - The address from Hunter is validated as an email and lower-cased; anything with spaces, line breaks or extra parameters is dropped.
   - Every part of the link is percent-encoded, so an address can't add a `cc` or `bcc`. The page escapes everything it shows.
   - Nothing is sent: Gmail opens a draft, and the user reads it and presses Send.
   - The address never reaches the AI service or the logs. httpx's own request logging, which would print the finder URL with the person's name, is pinned to WARNING.

## Block 8: the tracker, follow-ups and background work (2026-12-07)

### What was built

- **"I applied"** on the job page creates an application. Its channels (applied on the site, asked for a referral, emailed someone) come pre-ticked from what the user marked sent, and those actions go into its history with their own dates. Marking something sent later adds the channel and an event.
- **The plan:** `next_action` and `next_action_at` on each application, computed in pure functions (`tracker/plan.py`) in IST calendar days: check on day 5, follow-ups on days 7 and 14, close on day 21. The user can change the days.
- **The daily pass** (`tracker/followups.py`): what's due, one row-locked step per application (`SELECT … FOR UPDATE SKIP LOCKED`), one step per run.
  - Day 5: "Any reply from {company}?" → a three-button page.
  - Days 7 and 14: follow-ups to the people reached → "Follow-up ready".
  - Day 21: "No response" and a reminder about pending connection requests.
- **The follow-up graph (AI service):** `load → decide → draft | template → fill`, behind `POST /v1/followups/draft`. The model writes one message with placeholders; it's used only if it passes the checks, otherwise the user's template. Web stores the drafts and shows them with Open in Gmail, Copy, Open LinkedIn and **I sent it**.
- **Pages:** `/applications`, `/applications/<id>` (follow-ups, status buttons, channels and notes, history), the one-tap check, `/notifications` with a bell and unread badge in the header, and `/stats` (per channel, callback rate, median days to reply, small-sample note).
- **Background work:** `QStashBackend` for Django 6.1's Tasks framework, the signed `/internal/tasks/run` and `/internal/schedules/<name>` endpoints, a daily delivery count with an admin warning, `setup_schedules`, `run_followups --now`, and the nightly `maintenance` task (retention).
- **The UI went dark-first:** a slate-950 page, cards, tinted pills with rings, one set of components in `tailwind/input.css`, and every template moved to it.

### Why this design

- **The plan lives on the row.** A single indexed `next_action_at` (partial index on open steps) makes "what's due" one cheap query, and the step order is pure code that's easy to test with any clock. Events are history only; nothing is derived from replaying them.
- **One step per application per run.** If the schedule misses a few days, an application doesn't get a check, two follow-ups and a close in one morning. It catches up a step a day.
- **A failed follow-up stays due.** If the AI service is down, nothing is half-done: no notification, no step skipped. The next run tries again.
- **The message carries only a row id.** Arguments stay in Postgres, so nothing personal sits in QStash's logs, and the row is the single record of status, attempts and the error class.
- **Publish on commit.** QStash can deliver within milliseconds; publishing inside the transaction could deliver an id whose row isn't committed yet. `transaction.on_commit` closes that gap, and a 404 is retried anyway.
- **Idempotent runner.** QStash delivers at least once. A row that succeeded answers 200 without running; a row running right now answers 202; a row stuck in RUNNING longer than a function can live was cut off and runs again.
- **Schedules run inline.** A schedule that enqueued a task would cost two messages per run on a shared 1,000-a-day budget. Running at `/internal/schedules/<name>` costs one, and still records a row.

### Alternatives considered

- **Celery, RQ or Huey:** each needs a broker and a worker process that's always on. Vercel's functions aren't, and there's no free always-on host in the stack. QStash turns a queue into HTTP calls that a serverless function can answer.
- **Vercel Cron:** Hobby allows daily crons but has no queue, no delays, no retries and no per-message signing. QStash does all four, and EarlyBird already uses it.
- **Running the follow-up rules in the AI service's graph, as the spec sketches:** the AI service would need to write tracker tables and notifications. Keeping "what's due" and "who gets one" next to the tables, and only the words in the AI service, keeps one owner per table.
- **Waiting for the day-5 answer before the day-7 follow-up:** most people never tap. The plan moves on, and a tap at any time still ends it.
- **Event sourcing the application** (status derived from events): more flexible, but every list page would replay events. The status and plan are columns; events are the history.

### What breaks first

- **10× users:** the 10:15 pass does one AI call per follow-up step. At a few hundred due steps a morning, 200 seconds isn't enough; the task already hands the rest to a fresh task (same `now`), so it spreads out, but each hop is another QStash message.
- **100× users:**
  - The QStash budget. Each follow-up batch could become its own task with QStash's parallelism (max 10 on the free plan), but messages are the scarce resource. Batching several applications per AI call (one call, many people) is the better fix.
  - Notifications grow fastest. Read ones go after 60 days, but unread ones stay forever; a cap per user would be needed.
  - The stats query loads every application of a user into Python. Fine for hundreds; a `GROUP BY` over `unnest(channels)` would be needed for heavy users.

### Likely interview questions

1. **QStash delivers at least once. How do you avoid running a task twice?**
   The message carries only the `task_results` row id, and the runner claims the row under `SELECT … FOR UPDATE`. A row that already succeeded answers 200 and doesn't run; one that another delivery is running answers 202. A row stuck in RUNNING for longer than Vercel lets a function live (6 minutes) was cut off, so it runs again. On top of that the tasks are written to be safe twice: the follow-up pass only takes steps that are still due, under a row lock with `SKIP LOCKED`, and the clean-up is a set of bounded deletes. Publishing uses the row id as QStash's deduplication id too.

2. **How do you know a request to `/internal/tasks/run` really came from QStash?**
   QStash signs every delivery with a JWT in `Upstash-Signature`, made with the account's current or next signing key. The JWT's subject must be exactly our URL and its `body` claim the SHA-256 of the exact bytes received, with issuer, expiry and not-before checked (5 seconds of clock tolerance). We verify with the SDK's `Receiver`, accept either key so rotation doesn't break anything, and fail closed when no keys are configured. Tests sign requests with test keys and check the other URL, changed body, expired, wrong issuer and missing cases.

3. **How did you test a 21-day plan without waiting 21 days?**
   The plan is pure functions of the application time and the user's days, and the pass takes `now` as an argument everywhere (`run_due(now)`, the task's `now` string, `run_followups --now`). The integration test applies on 1 December IST, then runs the pass at 10:15 IST on days 4, 5, 5 again, 7, 14 and 21. It checks the notifications, the drafts the mocked AI service returned, the request it was sent (first names only), the plan after each step and the close with the withdraw reminder. The same `--now` is how Yuvraj walks it by hand in the runbook.

## Block 9: trials, the daily budget, your own Gemini key, privacy (2026-12-07)

### What was built

- **Who pays, in one place per service.** `ai/shortlist_ai/quota.py` decides and enforces; `web/shortlist/runs/trials.py` shows the same answer on the job page before the click. A saved key that works pays for everything. Otherwise Shortlist's key pays, inside a per-Pacific-day budget, with 2 free runs per account (admins: no run limit, same budget). A key that stopped working is asked for again; there's no silent switch to Shortlist's key.
- **Trials as a reservation.** `UPDATE profiles SET trial_runs_left = trial_runs_left - 1 WHERE … > 0 RETURNING` in the same transaction as the run insert, so a refused insert (one active run per user) gives it back. `runs.trial_reserved` marks a held trial: consumed at the review screen, refunded on failure, a "No" at the deal-breaker question, a stale run or a question left for a day. The settle is `UPDATE runs SET trial_reserved = false WHERE id = … AND trial_reserved RETURNING user_id`, so it happens exactly once.
- **The concurrency cap** is a transaction-scoped advisory lock plus a count of app-key runs started in the last 10 minutes. Own-key runs aren't capped.
- **Metering.** `MeteredLLM` and `MeteredEmbedder` wrap the clients and UPSERT `llm_usage_daily` (Pacific date, key owner, model) after each successful call. A counter that can't be written is logged, never raised.
- **The own key** is decrypted only to build that request's clients. Google's 400 `API_KEY_INVALID` (checked against the live API) marks it invalid and shows "add it again"; its daily limit says when it resets, in IST.
- **Privacy.** A public `/privacy` data map, a JSON export (no embeddings, key values or share tokens), and delete everything: Storage first (header-signed SigV4 DELETE, tested against AWS's published example), then checkpoints, usage rows and the user in one transaction, then sign-out.

### Alternatives considered

- **Count trials when the run starts, with no refund:** simpler, but a Gemini outage would burn people's only 2 runs. The spec asks for a refund, and a reservation makes it exact.
- **Decrement trials at the end of the run:** two parallel starts could both pass a `trial_runs_left > 0` check. Reserving with a guarded UPDATE can't overspend.
- **A Redis or in-memory counter for the budget:** no Redis in the stack, and serverless instances don't share memory. One UPSERT per call into Postgres is cheap at this volume.
- **Checking the budget only in web:** the browser calls the AI service directly, so the AI service must enforce it. Web only predicts it for the page.
- **Presigned DELETE URLs for Storage:** Supabase's docs don't say which methods presigning covers; header signing is what the AWS SDKs do.

### What breaks first

- **10× users:** the shared free budget runs out early in the day, so more people hit "try again after 1:30 pm IST" and must add a key. That is the design, but the page should say how many free runs are left today across everyone.
- **100× users:**
  - `llm_usage_daily` becomes a hot row: every app-key call updates the same (day, "app", model) row. A per-instance batch, or sharding the row by a small random bucket and summing, would spread the writes.
  - The advisory lock serialises every app-key start; that's fine at 2 concurrent runs, but a bigger cap would want a semaphore table.
  - Delete everything deletes PDFs one request at a time; S3's batch `DeleteObjects` (listed as supported) would cut it to one request per 1,000 files.

### Likely interview questions

1. **Two tabs click "Check my fit" at the same moment with 1 free run left. What happens?**
   Both transactions try `UPDATE … WHERE trial_runs_left > 0`. Postgres row-locks the profile, so the second waits and then sees 0 and gets no row back. That start is refused with "You've used your 2 free runs". The one-active-run index stops the second insert anyway, and its rollback returns anything it reserved.

2. **How is a trial refunded exactly once, even if the segment's clean-up runs twice?**
   The refund is conditional on the run still holding it: `UPDATE runs SET trial_reserved = false WHERE id = … AND trial_reserved RETURNING user_id`. Only the call that flips it gets a row back and adds 1 to the profile, in the same transaction.

3. **Why is the reset time "1:30 pm IST" in winter and "12:30 pm" in summer?**
   Gemini's daily quotas reset at midnight Pacific time. India has no daylight saving time, so the gap is 13.5 hours under PST and 12.5 hours under PDT. The code takes the next Pacific midnight with `zoneinfo` and converts it to `Asia/Kolkata`. Tests cover both seasons and both days the US clocks change.

## Block 10: EarlyBird's jobs, Telegram linking, notifications and auto-prepare (2026-12-07)

### What was built

- **A Kafka consumer that runs as a scheduled task.** Vercel has no long-lived processes, so a QStash schedule starts one tick every 15 minutes (`web/shortlist/integrations/earlybird/consumer.py`). A tick reads EarlyBird's three topics as the group `shortlist` for up to 25 s or 500 messages. Each event is applied in its own transaction together with a `processed_events (event_id, consumer)` row, so a replayed event is a no-op. A database lease stops two ticks from overlapping.
- **Offsets are stored only after the database commit.** With `enable.auto.offset.store=false`, an offset is stored only once its transaction has committed, and all stored offsets are committed together at the end of the tick. A crash replays a few events, which idempotency absorbs. A partition the group has never committed starts at its end (no backfill), and that start is committed straight away. Otherwise `latest` would jump to the end on every tick and lose whatever arrived between ticks.
- **The events as EarlyBird really writes them.** The envelope, type names, field types (`userId` is a long), size caps and PEM handling were read from EarlyBird's code, not taken from the spec. Anything unreadable goes to `dead_letters` and the tick moves on. An alert that arrives before its posting waits in `pending_alerts` for up to 24 hours.
- **HMAC both ways.** `X-Signature: t=…,v1=hex(HMAC-SHA256("t.body"))`, with a 5-minute window and a constant-time compare. Three fixed vectors are shared with EarlyBird's tests, so the Java and Python sides can't drift.
- **Linking.** An 8-character code (no 0/O/1/I) lasts 10 minutes and comes with a Telegram deep link. EarlyBird's bot posts the code back, signed, and the link row is written under `select_for_update`.
- **Notifications.** After its transaction commits, every notification also goes to the bot: up to 3 retries on 5xx, 408 and 429, and a 404 unlinks the user. If the bot keeps failing, sending pauses for 5 minutes so a batch of follow-ups isn't held up.
- **Auto-prepare.** A strong-enough alert for a user with their own Gemini key creates a queued run, which goes to QStash. QStash calls the AI service's signed `/internal/runs/{id}/execute`, which claims the run once and runs it to its first pause. QStash's callback then tells web to notify the user, and a sweep on every tick catches any callback that never came.

### Alternatives considered

- **An always-on consumer (a worker dyno, Fly machine or Cloud Run):** the most natural fit for Kafka, but none of these is free without a card. A 15-minute tick costs 96 QStash messages a day and keeps everything on Vercel.
- **Auto-commit:** simpler, but it commits offsets for messages whose transaction may still fail. Manual commits after the database plus idempotent apply give at-least-once delivery with no duplicates.
- **Kafka transactions or exactly-once:** they only cover Kafka-to-Kafka. The sink here is Postgres, so the standard answer is an idempotency key in the same database transaction.
- **Polling the run from web instead of a QStash callback:** each poll would be another QStash message or a long-held function. The callback is one signed request, and the sweep covers the rare miss.
- **Running auto-prepare inside the consumer tick:** a run can take minutes and the tick has 25 s. Handing it to the AI service through QStash keeps the tick short and lets QStash's retry and timeout rules apply.

### What breaks first

- **10× users:** more alerts per tick. 500 messages × one transaction each is fine, but the 3-a-day auto-prepare cap and the own-key requirement keep the expensive part small. Telegram delivery is synchronous in the task, so a big follow-up batch while EarlyBird is slow would hit the pause; a per-notification QStash message would decouple them.
- **100× users:**
  - A 15-minute tick adds up to 15 minutes of lag. A long-lived consumer (or a webhook from EarlyBird) would be needed for "find jobs first" to stay true.
  - One consumer per group means one tick does all the work. More partitions plus parallel ticks with separate leases per partition, or a real consumer fleet, would spread it.
  - `processed_events` grows by every event times 7 days. Partitioning it by day, or dropping the table in favour of natural keys (unique `eb_alert_id`, upsert by `eb_posting_id`), would cut it.

### Likely interview questions

1. **Your consumer crashes after the database commit but before the Kafka commit. What happens?**
   The next tick reads those messages again from the last committed offset. Each event's `processed_events` insert hits `ON CONFLICT DO NOTHING` and returns no row, so the event is skipped and counted as a duplicate. That's at-least-once delivery with idempotent processing, which is exactly-once in effect.

2. **Why not just set `auto.offset.reset=latest` and stop there?**
   `latest` only applies when the group has no committed offset. If nothing arrives during the first tick, nothing gets committed, so the next tick starts again at the new end and skips whatever arrived in between. In `on_assign` the code records the high watermark of each partition that has no committed offset, and commits it at the end of the tick even if no message came.

3. **How do you stop a forged request from linking someone else's Telegram account?**
   The link endpoint needs an HMAC over the timestamp and raw body, using a secret only EarlyBird and Shortlist hold. The timestamp must be within 5 minutes and the compare is constant-time. The code itself is random, single-use, expires in 10 minutes, and is redeemed under a row lock. An attacker needs both the secret and a live code the user generated, which only the user can see.

## Block 11: the interview practice link and production setup (2026-12-07)

### What was built

- **Practice for this interview ↗** (`web/shortlist/jobs/prep.py`). It fills EarlyBird's own `PREP_LINK_TEMPLATE`: same placeholders, same form encoding, same "empty hides it" rule. It then appends what only Shortlist knows: `gaps`, the skills the user's newest fit report marked missing or partial, minus anything a proven requirement shows, and `source=shortlist`.
- Fit-report rows are matched back to the job's requirements by id *and* text, so a job re-parsed after the run can't attach the wrong skills.
- The button sits quietly under the job title and on the application page. When the application's status is **Interview**, both pages show it as a green card listing the gaps. The link carries everything; AI Mock Interview needs no API.
- **The Appendix B prompt** was written against AI Mock Interview's real code (`/dashboard/new`, `prefillFromLink`, its 120-character limits, Clerk's protected routes), not the spec's guess.
- **Production runbook:** prod accounts, new secrets, and per-environment values in Vercel. The site keeps its address, so nothing that points at it has to change.

### Alternatives considered

- **An API between Shortlist and AI Mock Interview:** it could pass the whole job description and the resume, but it would need auth, a shared secret, a data-sharing story and a privacy-page row. A link with a few public facts (title, company, skill names) is enough to shape the questions, and the user sees exactly what goes over.
- **Gaps as requirement text:** "3+ years with Kafka in production" says more than "Kafka", but long free text in a URL is fragile, and the other app would have to feed user-controlled prose into a prompt. Short skill names keep the link small and the injection surface tiny.
- **A new address for production:** a fresh Vercel project per environment is cleaner. But re-pointing QStash schedules, EarlyBird, Google's redirect and the AI service's URL is several manual steps that can each silently break. Keeping the address and swapping values per environment avoids all of them.

### What breaks first

- **10× users:** nothing in the link itself. Each page view runs one extra query (the newest fit report), served by the `runs (user, job, created_at desc)` index.
- **100× users:** AI Mock Interview's free tier, not Shortlist. Every interview-stage user would be steered there, so its daily limits (shown on its form) become the bottleneck. A per-source quota or a "practice later" queue on its side would follow.

### Likely interview questions

1. **Why put the gaps in a URL? Isn't that leaking data?**
   The link carries a job title, a company and up to 13 skill names, all from the public job post. It holds no name, email or resume text, and the user clicks it themselves. The gaps reveal what the fit check thinks the user lacks, which is why they go only to an app the same person signs into. The receiving side treats every value as untrusted: limited, escaped, and fenced in prompts.

2. **How do you keep EarlyBird's link and Shortlist's link from drifting apart?**
   Both read the same `PREP_LINK_TEMPLATE` with the same placeholders and the same encoding (Java's `URLEncoder` vs Python's `quote_plus`, both form encoding). Shortlist only appends parameters, and only when the template doesn't already define them. A unit test pins the exact URL for EarlyBird's default template.

3. **What stops a stale fit report from showing the wrong gaps?**
   Report rows reference requirements by position (`r1`, `r2`, …). If the job is re-parsed, those positions can point at different requirements. Each row's text must equal the current requirement's text before its skills are used. Otherwise that row adds nothing, and the link simply has no gaps.

## Block 12: evals, tracing, errors and /status (2026-12-07)

### What was built

- **Evals** (`ai/evals/`): 3 fictional candidates and 30 labelled job posts go through the agent's own functions in the graph's order: parse, retrieve, fit check, deal-breakers, draft, verify, critic with redrafts, settle, render, "why me", messages. Only the database is left out: evidence is embedded with the real embedder and searched in memory.
- **A different model judges.** Gemma 4 reads each claim next to its cited evidence and says what isn't supported. Its reply is parsed from text with one repair retry, and a claim it skipped counts as unsupported.
- **Thresholds** in a YAML file: zero unsupported claims, zero injected skills, every citation real, at least 90% of proven must-haves covered, one-page PDFs, deal-breakers found correctly, messages within limits. `evals.yml` runs the quick suite (every trap) on PRs touching `ai/` and the full suite weekly; the table lands in the job summary.
- **Langfuse:** one trace per run (trace id = the run's UUID as 32 hex characters), a span per segment, and LangChain's callback handler under it for node spans and generations with tokens. The SDK's own `mask` hook rewrites every input and output before export.
- **Sentry** in both services, with sentry-sdk 3's new `data_collection` turned all the way down and a `before_send` scrubber. ERROR log lines become events (so a poison Kafka message alerts), and nothing goes to Sentry's Logs product.
- **JSON logs** on the standard library's logging (web: its own small JSON formatter, since structlog cost 20 to 40 ms of each cold start; AI: structlog's formatter), with Vercel's request id bound per request and echoed in `X-Request-Id`.
- **`/status`** for staff: today's budgets as meters, EarlyBird's consumer (last poll, the lag it now measures, failures, pending alerts, dead letters), the run failure rate and p50/p95 wait to the first stop, failed and stuck tasks, and PDL/Hunter errors by kind (a new counts-only table).

### Alternatives considered

- **Evals against a real database:** more faithful retrieval (Postgres's `ts_rank_cd`), but CI would need the schema and seed data, and the laptop has no Postgres. In-memory retrieval with the same fusion function keeps the evals runnable anywhere; the gap is recorded as a spec delta.
- **The writer model as its own judge:** cheaper, but a model is lenient with its own phrasing. A different model family catches more, and Gemma is free on the same key.
- **Masking only in our code, before calling the LLM:** contact details are already removed before Gemini. But traces also capture graph state and drafted messages (which hold the user's name), so the mask has to run inside the tracing SDK, on everything it exports.
- **Pinning sentry-sdk 2 to keep `send_default_pii=False`:** simpler to read, but it pins an old major version. Version 3's `data_collection` is more explicit about each category, and its defaults (user info, bodies, local variables all on) are exactly why it needs setting.

### What breaks first

- **10× users:** Langfuse Hobby's 50k units a month. A run is roughly 30 observations, so about 1,500 runs a month fit; beyond that, sample traces (Langfuse's `sample_rate`) or trace only failures. The quick evals also share the dev key's free daily requests.
- **100× users:** `/status` aggregates 7 days of runs and events on every load; it would want a nightly summary table. Sentry's 5k errors a month go fast if one bug repeats: rate-limit by fingerprint, or fix faster.

### Likely interview questions

1. **How do you know the resume doesn't invent things?**
   Three layers. The writer can only cite evidence ids it was given, and unknown ids are dropped. A deterministic check compares numbers, technologies and scale words against the cited evidence, and a model check reviews the rest before the user sees anything. Then the evals measure it from outside: a different model judges every claim on 30 labelled jobs, and CI fails if one unsupported claim or one injected skill gets through.

2. **How do you trace LLM calls without leaking personal data?**
   Contact details never reach the model, and the tracing SDK masks everything again before export: emails, phone numbers, links and the user's own name become placeholders, user ids become a salted HMAC, and secret-looking keys are dropped. A test runs a real LangGraph graph through a real Langfuse client into an in-memory exporter and asserts that nothing personal comes out. That test caught a real bug: a phone number at the end of a sentence slipped past the regex.

3. **Why is p95 "wait to the first stop" and not run duration?**
   A run pauses at the review screen for as long as the user likes, and its start time resets with each resume, so wall-clock duration measures the user, not the system. What users feel is how long they wait before Shortlist needs them: the first review screen, question or end. That comes from the run's own event timeline.

## Block 13: demo mode, Docker, security scans and performance (2026-12-07)

### What was built

- **A read-only demo.** "Try the demo" (a CSRF-protected `POST /demo`) signs a visitor in as one shared, made-up account: Asha Verma, a backend engineer in Pune, with Microsoft's fictional company names. Four jobs (an "apply" at 88, a "stretch" at 71, a "skip" capped at 40 by a years deal-breaker, one not yet checked), approved resumes, messages, five applications at different stages, and notifications. Scores come from the same formula as the AI service, and run messages and notifications reuse the app's own texts. The account is built on the first visit and rebuilt after a week.
- **Read-only in three layers.** `DemoMiddleware` refuses every write before the view runs, with a note (a redirect with a message, a toast for HTMX, JSON for `/ai/token`). Every read runs in a transaction that's rolled back, so even "opening notifications marks them read" changes nothing. A context variable makes every outside client (AI service, PDL, Hunter, GitHub, Gemini, Storage, QStash, EarlyBird, job links) raise before sending. The PDF link goes to a static sample rendered by the AI service's real renderer.
- **Docker, in CI only.** Multi-stage `python:3.13-slim` images built with `uv sync --locked` (a `serve` dependency group adds gunicorn and WhiteNoise, or uvicorn), non-root, with health checks. `docker-compose.yml` adds Postgres with pgvector and Adobe S3Mock. The smoke test walks the demo signed out, then makes a second fictional user through the real services and runs one fake application over HTTP: token → run → review → approve → the PDF read back from storage.
- **Security scans:** CodeQL for Python, JavaScript and the workflows (security-extended queries), and Dependabot for both `uv` lockfiles, both Dockerfiles and the actions.
- **Performance pass:** Django 6.1's `FETCH_PEERS` on the list pages, tests that list pages run the same number of queries for one row or many, index-path checks with `EXPLAIN ANALYZE` plans in the CI summary, and warm server times measured from the app's own `Server-Timing` header in the compose stack (p95 under 14 ms on every demo page). Expired sessions are now cleared nightly.

### Alternatives considered

- **A demo with its own database or schema:** fully isolated, but twice the migrations and connection settings on a free Postgres. One account plus a rolled-back transaction per request gives the same "nothing changes" guarantee with no extra infrastructure.
- **Blocking outside calls by monkeypatching httpx in demo requests:** shorter, but it misses clients that don't use httpx (QStash's SDK, Kafka) and hides intent. A one-line `guard()` at the top of each client is explicit and testable.
- **MinIO for storage in compose:** the usual choice, but MinIO stopped publishing community images in October 2025. S3Mock is maintained, accepts SigV4 requests as they are, and needs no setup beyond one environment variable.
- **Driving the onboarding screens in the smoke test:** the most faithful, but fake extraction never matches an uploaded PDF word for word, so the confirm screen would flag every line. Seeding through the same service functions (`save_confirmed`, `embed_pending`, `add_job`) still crosses the web → AI boundary over HTTP.

### What breaks first

- **10× users:** the demo is one shared account, but visitors can't affect each other because nothing they do is saved. What grows is the session table (one row per visit), which the nightly clean-up now handles. Dependabot's weekly PRs also need someone to merge them.
- **100× users:** the docker smoke test times pages on a runner with a local Postgres, not on Supabase through the pooler; real p95 would need production measurements (Vercel Observability) and probably caching the stats page.

### Likely interview questions

1. **How do you make a demo account that can't be changed?**
   Three independent layers. Writes are refused in middleware before any view runs. Reads run inside `transaction.atomic()` with `set_rollback(True)`, so a view that writes as a side effect (marking notifications read) changes nothing. And a context variable set for demo requests makes every outside client raise before sending, so no page can spend someone's API credits or send a message. Tests check each layer, including that no HTTP request leaves during a demo page.

2. **Your Docker images are only built in CI. How do you know they work?**
   The docker workflow builds both and runs a smoke test against the composed stack on every PR: health checks, the demo, then a whole fake application across both services, ending with the PDF read back from the S3 stand-in. The same test measures warm page times and fails above the 300 ms target. Together with the Postgres integration tests, CI caught three real bugs before merge: the demo's sample jobs collided on a unique constraint, the job details panel called the AI service during a demo page, and the smoke user had no profile row yet.

3. **What are Django 6.1's fetch modes, and why use them if you already use `select_related`?**
   `select_related` covers the relations you know a template will touch. `FETCH_PEERS` covers the ones you didn't think of: when a lazy load happens on one row, Django loads that field for every row from the same queryset in one query, so an N+1 becomes 2 queries. `FETCH_RAISE` turns lazy loads into errors, which is useful in tests. The query-count tests then pin the behaviour: the same count for one row or many.

## Block 14: the docs (2026-12-07)

### What was built

- **The README, as the spec's section 14 asks:** the pitch, "How it works" in five steps, the architecture and the agent graph as Mermaid diagrams, the "nothing invented" design and its evals, the stack and why Django + FastAPI, a "running on free tiers" table (each service, its limit, how the design copes), dated numbers, a privacy summary, limitations and a roadmap. Numbers that can only come from production (run p50/p95, eval scores, storage, callback rates, cold start) are listed as pending, with where to read each. The long walkthroughs moved to `docs/how-it-works.md`.
- **12 architecture decision records** (`docs/adr/`): context, decision, consequences, alternatives. Two services; LangGraph with Postgres checkpoints; nothing invented; contact details never reach the LLM; free tiers with trials and own keys; QStash-backed tasks; the Kafka consumer as a scheduled tick; SSE with a polling fallback; Typst; nothing sent on the user's behalf; the read-only demo; Docker in CI only.
- **The runbook's last sections:** backups and a restore drill with plain `pg_dump` (Supabase's own dump command needs Docker); rotating each of 14 secrets, with the no-downtime path where the provider has one; what to do when Gemini's budget runs out, Supabase pauses, Kafka is down or QStash nears its limit; and deleting a user by hand with the same code as the button.
- **A final privacy pass:** the data map was missing GitHub import, Open in Gmail, and the security-event log. They're now in both the in-app page and `docs/privacy.md`.
- **Dependabot keeps Python on 3.13:** its first run proposed `python:3.15-slim` images, which would test something Vercel doesn't run.

### Alternatives considered

- **Everything in the README:** one place to look, but nearly 200 lines of internals before "how do I run it". The README now answers "what is it, why trust it, how do I run it", and links the internals.
- **Backups from a scheduled GitHub Action:** automatic, but workflow artifacts on a public repository are readable by anyone who can read the repository, and the dump holds everyone's resumes. Backups stay manual, on the owner's machine.
- **`SECRET_KEY_FALLBACKS` for Django's secret:** rotation without signing everyone out. At this size a one-time sign-out is acceptable; it's a two-line change when it isn't.

### What breaks first

- **10× users:** manual weekly backups are the weak point (a person forgets), and the 500 MB database gets closer. The retention rules buy time; beyond that the free plan is the limit, not the code.
- **100× users:** the docs drift. Dashboards move buttons, and hand-copied numbers go stale. The numbers table would need to come from `/status` automatically, and the runbook's click paths would need a dated re-check each quarter.

### Likely interview questions

1. **How do you stop an LLM from inventing experience on a resume?**
   It never writes from scratch: it picks and rewords the user's own lines, citing evidence ids, and never writes company names, titles or dates. Code then checks every number (by value, so "1.2k" matches "1,200") and every known tech term against the cited evidence, and a second model call checks each reworded line in one batch. Failures are redrafted twice, then fall back to the original line. The user reviews every change, and an edit that names something unproven needs a second confirmation that the server re-checks. Evals with a different model family as judge measure what slips through, with traps such as an instruction hidden in a job post.

2. **How do you rotate an encryption key without downtime?**
   `FIELD_ENCRYPTION_KEYS` is a MultiFernet list: the first key encrypts, and any key decrypts. Put the new key first and keep the old one, deploy both services, run `rotate_encryption` to re-encrypt every stored key and phone number, then remove the old key. The one rule: never remove the old key before the re-encryption has run, or what's still encrypted with it can't be read.

3. **How do you keep documentation honest?**
   I treat it like code and check it. After writing the ADRs, a separate review read them against the code and found about 20 statements that didn't hold. One said 10 of the eval jobs were traps; there are 5. Another said keys "live only in the AI service", but web holds the PDL and Hunter keys. A third rejected WebSockets because Vercel didn't support them; Vercel added them in 2026. Each was fixed against a file and line, and facts that come from outside go in `spec-deltas.md` with a date and a source.
