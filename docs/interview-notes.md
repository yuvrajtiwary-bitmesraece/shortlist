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
