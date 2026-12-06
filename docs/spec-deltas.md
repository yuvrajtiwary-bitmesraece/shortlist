# Where reality differs from the spec

Rule 3 of the spec says to verify facts and record differences. Each entry gives the date it was checked and its source.

| Date | Spec says | Reality | What we do |
|---|---|---|---|
| 2026-12-06 | Embedding model `gemini-embedding-2-preview` | The preview shut down on 2026-11-06. The stable `gemini-embedding-2` was released in April 2026. ([deprecations](https://aistudio.google.com/docs/deprecations)) | `GEMINI_EMBED_MODEL=gemini-embedding-2` |
| 2026-12-06 | "a Gemma 4 model" as the judge | The free tier offers `gemma-4-31b-it` and `gemma-4-26b-a4b-it` (free tier only; not offered on paid). ([models](https://aistudio.google.com/docs/models)) | `GEMINI_MODEL_JUDGE=gemma-4-31b-it`. Revisit in Block 12. |
| 2026-12-06 | `gemini-3.1-flash-lite` as the fallback | Stable, but it shuts down on **2027-05-07**. | Keep it as the fallback for now; pick a new fallback before May 2027. |
| 2026-12-06 | Free-tier RPM/RPD as reported by developers | The docs don't publish free-tier numbers; only the per-project page at aistudio.google.com/rate-limit shows them. | Yuvraj reads them from that page; the budget defaults are confirmed against them. |
| 2026-12-06 | Create a key in AI Studio | Projects created outside AI Studio may need **phone verification by QR code** before the free tier works (`403 FREE_TIER_VERIFICATION_REQUIRED`). Since 2026-05-28, new keys are bound to a service account. | Added to the runbook. |
| 2026-12-06 | Use separate Supabase orgs if slots run out | The 2-free-project limit counts across **all orgs where you're Owner/Admin**, so a second org doesn't help. | Prod needs a separate Supabase account (prod Google account). |
| 2026-12-06 | Turn off the Data API | It's a checkbox on the new-project form; for existing projects it's under Integrations → Data API. Since 2026-10-30, new `public` tables aren't exposed without explicit GRANTs anyway. | Uncheck it at creation. The revoke migration (spec section 7) stays as defense in depth. |
| 2026-12-06 | Restore from Supabase's daily backup (if available) | The free plan has **no backups** (Pro+). | The runbook uses manual `supabase db dump`. |
| 2026-12-06 | Mumbai region | Free orgs must click "Need a specific region?". Some free accounts are in an experiment that limits specific regions to Pro. | If Mumbai is blocked: Singapore + Vercel `sin1`. |
| 2026-12-06 | Google OAuth setup | The console is now "Google Auth Platform" and has a new **Personal** user type that can't be changed later. Client secrets are viewable only once, at creation. | Runbook: choose External; copy the secret immediately. |
| 2026-12-06 | Gemini docs at ai.google.dev | ai.google.dev/gemini-api/docs/* now redirects to aistudio.google.com/docs/*. | Use the new URLs. |
| 2026-12-06 | Pooler: psycopg `prepare_threshold=None`; "LangGraph's docs show `0`, so verify" | In psycopg 3, `None` turns prepared statements **off**; `0` prepares **every** query, which breaks behind the transaction pooler. Django already sets `None` by default for psycopg 3 (checked in `django/db/backends/postgresql/base.py`). | Django: set explicitly anyway. Block 3: give LangGraph's checkpointer connections `prepare_threshold=None`, not the `0` from its docs. |
| 2026-12-06 | (not in spec) | psycopg has **no connect timeout** by default, so an unreachable database hangs a request until the platform kills it. | `connect_timeout: 10` in every environment. |
| 2026-12-06 | allauth Google sign-in | allauth reads its `SocialApp` table on every page that shows a sign-in button, even when the client is configured in settings: one extra query per anonymous page view. | A small adapter builds the app from settings only. Anonymous pages now make 0 queries. |
| 2026-12-06 | Vercel FastAPI entrypoint `shortlist_ai/app.py` | Vercel only auto-detects `app.py`, `index.py`, `main.py`, … at the root or in `src/` or `app/`. | `[tool.vercel] entrypoint = "shortlist_ai.app:app"` in `ai/pyproject.toml`. |
| 2026-12-06 | `web` build command (migrate, collectstatic) | The docs don't say whether a custom `vercel.json` buildCommand turns off the automatic `collectstatic`. A `[tool.vercel.scripts] build` hook runs after dependencies are installed. | Build hook `scripts/vercel_build.py`: `check --deploy`, `migrate` (session pooler), `collectstatic`. Confirm static files on the first deploy. |
| 2026-12-06 | `httpx` (+ `respx`) | Starlette 1.10's TestClient prefers **`httpx2`** (pydantic/httpx2, 2.18) and warns about `httpx`. | `ai` tests use `httpx2`. Block 2 decides the HTTP client for `web` (and whether `respx` supports `httpx2`). |
| 2026-12-06 | HTMX 2 | Latest 2.x is 2.0.11; htmx 4 is tagged `next`. | Vendored 2.0.11 (integrity-checked). |
