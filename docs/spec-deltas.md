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
