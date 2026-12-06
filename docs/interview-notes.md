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
