# Runbook

Click paths were checked against the official docs on 2026-12-06. Dashboards change, so if a button has moved, search the page for its name.

Never turn on billing anywhere. If a screen offers a free trial that asks for a card, skip it.

---

## 1. First-time setup: dev environment (Block 0)

Use the **dev** Google account (the one ending 699) for A and B. As you go, paste values into `web/.env` and `ai/.env`. Both files already exist; the table at the end of this section says what goes where.

### A. Google Cloud: project and Google sign-in

1. Go to [console.cloud.google.com](https://console.cloud.google.com) and sign in with the dev account.
2. Open the project picker (top left) → **New project** → name `shortlist-dev`, organization "No organization" → **Create**. Then select the new project.
3. Go to [console.cloud.google.com/auth/overview](https://console.cloud.google.com/auth/overview) → **Get started**.
   - **App information:** App name `Shortlist`, User support email = the dev account → **Next**.
   - **Audience:** choose **External** → **Next**. Don't choose **Personal**: it works only for your own account and can never be changed.
   - **Contact information:** your email → **Next** → accept the policy → **Create**.
4. Go to **Audience** → **Publish app** → **Confirm**. The status should now read **In production**.
   - The basic scopes (`openid`, `email`, `profile`) need no Google verification.
   - Until you do the optional brand verification, the consent screen shows the domain instead of the name "Shortlist". That's fine.
5. **Data Access:** leave it alone. The sign-in scopes are already included.
6. Go to **Clients** → **Create client**.
   - Application type **Web application**, name `Shortlist web (dev)`.
   - **Authorized redirect URIs** → **Add URI** → `http://localhost:8000/accounts/google/login/callback/`
   - **Create**.
7. **Copy the Client ID and the Client secret right away.** Google shows the secret only once; after that, only its last 4 characters. If you lose it, rotate the secret on the client page.
   - Paste them into `web/.env` as `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`.
   - Changes can take from 5 minutes to a few hours to start working.

The redirect URI for the Vercel dev site is added in Block 1, once that site exists.

### B. Google AI Studio: the app's Gemini key

1. Go to [aistudio.google.com](https://aistudio.google.com) and sign in with the **same dev account**.
2. In the left panel, open **Dashboard** → **Projects** → **Import projects** → select `shortlist-dev` → **Import**.
3. If the project shows **Verify project**: click **Verify project** → **Verify device** → scan the QR code with your phone.
   - Projects created outside AI Studio may need this before the free tier works. Without it, calls fail with `FREE_TIER_VERIFICATION_REQUIRED`.
   - **Don't** pick the "set up billing" alternative.
4. Go to **API Keys** → **Create API key** → choose `shortlist-dev` → copy the key into `ai/.env` as `GEMINI_API_KEY`. New keys start with `AQ.` (53 characters); older ones start with `AIza` (39). Both work: Shortlist sends the key in the `x-goog-api-key` header and never checks its format.
5. Open [aistudio.google.com/rate-limit](https://aistudio.google.com/rate-limit) with `shortlist-dev` selected. Write down the requests per minute and per day for these models and send them to me:
   - `gemini-3.5-flash-lite`
   - `gemini-3.1-flash-lite`
   - `gemma-4-31b-it`
   - `gemini-embedding-2`

   The docs don't publish free-tier numbers, and the daily budgets in the settings depend on them.

### C. Supabase: dev database and storage

**Before you start:**
- You get **2 free projects**, counted across every organization where you're Owner or Admin. EarlyBird already uses one. Paused projects don't count.
- So `shortlist-dev` can be the second project on the account EarlyBird uses. **Production will need a separate Supabase account** (sign up with the prod Google account). A second organization under the same account doesn't help.

**Create the project:**

1. Go to [supabase.com/dashboard](https://supabase.com/dashboard) → **New project**.
   - **Organization:** yours.
   - **Project name:** `shortlist-dev`.
   - **Database password:** click **Generate**, then save it in your password manager. It's never shown again, and you need it for the connection strings. Letters and digits only are easiest; symbols must be URL-encoded later.
2. **Region:** click **Need a specific region?** → **South Asia (Mumbai)** `ap-south-1`. The region can never be changed.
   - If you see "Upgrade to Pro to choose a specific region" instead, **stop and tell me**. The fallback is Singapore for the database, with Vercel in `sin1`.
3. **Data access:** **uncheck "Enable Data API"**. Leave the other two boxes as they are; they don't matter once the Data API is off. Then **Create new project** and wait about 2 minutes.
   - If the project already exists, go to **Integrations** → **Data API** → **Overview** and switch off **Enable Data API**.

**Inside the project:**

4. Go to **Database** → **Extensions** → search `vector` → enable it, keeping the default schema `extensions`.
5. Go to **Storage** → **Files** → **New bucket** → name `pdfs`, **Public bucket off** → **Create**.
6. Go to **Storage** → **S3**.
   - Under **Connection**, make sure **S3 protocol connection** is on. Copy **Endpoint** → `STORAGE_S3_ENDPOINT` and **Region** → `STORAGE_S3_REGION`.
   - Under **Access keys**, click **New access key** → description `shortlist-dev` → **Create**.
   - Copy the **Access key ID** → `STORAGE_S3_ACCESS_KEY_ID` and the **Secret** → `STORAGE_S3_SECRET_ACCESS_KEY` now; the secret isn't shown again.
   - These keys bypass row-level security, so they're for the server only.
   - Put all four values in **both** `web/.env` and `ai/.env`.
7. Click **Connect** (top bar).
   - **Transaction pooler** (port 6543): copy the URI, replace `[YOUR-PASSWORD]` with your password, and set it as `DATABASE_URL` in both files.
   - **Session pooler** (port 5432): do the same and set it as `DATABASE_URL_MIGRATIONS` in both files.
   - Copy the host exactly as shown (`aws-…pooler.supabase.com`). Don't use the "Direct connection": on the free plan it's IPv6-only.

### D. GitHub: repo, secret protection, import token

1. **Repo:** create a **public** repo named `shortlist`, or tell me which account to use and I'll create it and push with `gh`.
   - If you create it on [github.com/new](https://github.com/new), add **no** README, license or .gitignore; the repo already has them.
2. In the repo, go to **Settings** → under **Security and quality**, click **Advanced Security**.
   - **Secret Protection** → **Enable** → **Enable Secret Protection**.
   - **Push protection** → **Enable**.
3. **Token for GitHub import (used in Block 2):**
   1. Profile picture → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
   2. Name it `shortlist-dev-github-import`, set an expiration, and set Resource owner = you.
   3. Repository access: **Public repositories**. Add **no** permissions.
   4. **Generate token** → copy it into `web/.env` as `GITHUB_TOKEN`.

### E. Vercel: two projects in Mumbai (after the repo is on GitHub)

1. Go to [vercel.com](https://vercel.com) and sign in with GitHub (the account that owns the repo) → **Add New** → **Project** → **Import** `shortlist`.
   - **Project name:** `shortlist-<x>`. Pick any short suffix; it becomes the `*.vercel.app` address.
   - **Root Directory** → **Edit** → `web`.
   - **Deploy.** The first deployment will fail because there's no app yet. That's expected; Block 1 fixes it.
2. In the project, go to **Settings** → **Functions** → **Function Regions** → choose **Mumbai, India (bom1)** → **Save**.
3. Repeat steps 1–2 with project name `shortlist-ai-<x>` and Root Directory `ai`.
4. Send me both addresses. Environment variables are added in Block 1.

### Where each value goes

| Value | `web/.env` | `ai/.env` |
|---|---|---|
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | ✓ | |
| `ADMIN_EMAILS` (your own Google emails, comma-separated) | ✓ | |
| `GEMINI_API_KEY` | | ✓ |
| `DATABASE_URL`, `DATABASE_URL_MIGRATIONS` | ✓ | ✓ |
| `STORAGE_S3_ENDPOINT`, `_REGION`, `_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY` | ✓ | ✓ |
| `GITHUB_TOKEN` | ✓ | |
| `DJANGO_SECRET_KEY` | already generated | |
| `AI_JWT_SECRET`, `FIELD_ENCRYPTION_KEYS` | already generated (same value in both) | already generated |

---

## 2. Sign-in locally and on the dev site (Block 1)

Until the production accounts exist (Block 11), both Vercel projects use the **dev** resources in every environment. Block 11 replaces the Production values with prod ones.

### A. Locally

1. Fill in `web/.env` and `ai/.env` (section 1).
2. In `web/`, run `uv run python manage.py migrate` and then `uv run python manage.py runserver`.
3. Open http://localhost:8000 → **Sign in with Google**. If your email is in `ADMIN_EMAILS`, http://localhost:8000/admin/ opens too.

### B. Vercel environment variables

In each project, go to **Settings** → **Environment Variables**. For every variable, tick **Production**, **Preview** and **Development**. You can paste several `KEY=value` lines at once into the first Key box.

**`shortlist-<x>` (web):**

| Variable | Value |
|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.prod` |
| `DJANGO_ALLOWED_HOSTS` | `shortlist-<x>.vercel.app` |
| `WEB_BASE_URL` | `https://shortlist-<x>.vercel.app` |
| `AI_BASE_URL` | `https://shortlist-ai-<x>.vercel.app` |

Also add these with the same values as in your `web/.env`:
- `DJANGO_SECRET_KEY`
- `DATABASE_URL`
- `DATABASE_URL_MIGRATIONS`
- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `ADMIN_EMAILS`
- `AI_JWT_SECRET`
- `FIELD_ENCRYPTION_KEYS`

**`shortlist-ai-<x>` (ai):**

| Variable | Value |
|---|---|
| `AI_JWT_SECRET` | same as web |
| `FIELD_ENCRYPTION_KEYS` | same as web |
| `WEB_ORIGIN` | `https://shortlist-<x>.vercel.app` |
| `LLM_MODE` | `fake` (Block 2 switches it to `real`, section 3B) |

Environment variables only apply to new deployments. In each project, go to **Deployments** → the latest deployment → **⋯** → **Redeploy**.

### C. Google redirect for the dev site

1. Go to [console.cloud.google.com/auth/branding](https://console.cloud.google.com/auth/branding) (project `shortlist-dev`) → **Authorized domains** → add `shortlist-<x>.vercel.app` → **Save**.
2. Go to **Clients** → `Shortlist web (dev)` → **Authorized redirect URIs** → add `https://shortlist-<x>.vercel.app/accounts/google/login/callback/` → **Save**. It can take from 5 minutes to a few hours to start working.

Pull-request previews get a new URL on every push, so Google sign-in can't work there. Previews are checked through demo mode instead (Block 13).

### D. Check

- `https://shortlist-<x>.vercel.app/healthz` → `{"status": "ok", "database": "ok", …}`
- `https://shortlist-ai-<x>.vercel.app/health` → `{"status": "ok", "llm_mode": "fake", …}`
- Sign in with Google on the site. With an `ADMIN_EMAILS` account, `/admin/` opens.
- The browser's dev tools → **Network** → the page request shows a `Server-Timing` header.

---

## 3. Resume upload and evidence (Block 2)

### A. Locally

1. `ai/.env`:
   - `DATABASE_URL`: the same transaction-pooler URL as in `web/.env`;
   - `GEMINI_API_KEY`: the AI Studio key from section 1B;
   - `LLM_MODE=real`.
2. `web/.env`:
   - `AI_BASE_URL=http://localhost:8001`;
   - `GITHUB_TOKEN`: from section 1D (optional; only GitHub import needs it).
3. In `web/`, run `uv run python manage.py migrate`. This turns on pgvector, creates the evidence tables and removes Supabase's `anon`/`authenticated` access.
4. Start both services, each in its own terminal:
   - in `ai/`: `uv run uvicorn shortlist_ai.app:app --port 8001 --loop asyncio:SelectorEventLoop` (the `--loop` flag is needed on Windows; see section 4A);
   - in `web/`: `uv run python manage.py runserver`.
5. Open http://localhost:8000 → **Sign in with Google** → **Continue**.
6. **Upload your resume** (a text PDF) → **Read my resume**. It should take under 20 seconds.
7. On **Check what we read**:
   - fix anything wrong;
   - look at any line marked "Not word for word" and fix it;
   - **Save my profile**.
8. On **Your evidence**, wait for **✓ Search index ready**.
   - Optional: type your GitHub username → **Import from GitHub**.
9. Try the search the fit check will use, in `web/`:

   ```sh
   uv run python manage.py search_evidence --email you@gmail.com "Django REST APIs" "PostgreSQL performance"
   ```

   Each query should list your matching bullets first.

Without a Gemini key, leave `LLM_MODE=fake`. The AI service then returns a fixed, fictional profile, so you can click through the pages.

### B. Dev site (Vercel)

Add these environment variables (tick all three environments), then redeploy both projects:

| Project | Variable | Value |
|---|---|---|
| `shortlist-ai-<x>` | `DATABASE_URL` | same as web (transaction pooler, port 6543) |
| `shortlist-ai-<x>` | `GEMINI_API_KEY` | the dev AI Studio key |
| `shortlist-ai-<x>` | `LLM_MODE` | `real` |
| `shortlist-<x>` | `GITHUB_TOKEN` | from section 1D |

The web build runs `migrate`, so the new tables appear on the first deploy.

### C. Check the Supabase hardening

In Supabase, open **SQL Editor** → **New query** and run:

```sql
select has_table_privilege('anon', 'public.evidence_items', 'select') as anon_can_read;
```

The result must be `false`.

### D. Send me

- whether steps A6–A9 worked, and how long the upload took;
- whether the top result of each search was the right bullet;
- any line the confirm screen marked "Not word for word".

Don't send the resume itself or any screenshots of it.

---

## 4. Jobs and the fit check (Block 3)

### A. Locally

1. Pull `main`, then run `uv sync` in both `web/` and `ai/`. This block adds trafilatura (web) and LangGraph with its Postgres checkpointer (ai).
2. In `web/`, run `uv run python manage.py migrate`. This creates `jobs`, `user_jobs`, `runs`, `run_events` and `fit_reports`, and removes Supabase's `anon`/`authenticated` access to them.
3. `ai/.env` needs both database URLs:
   - `DATABASE_URL`: the transaction pooler, port 6543 (already set in section 3);
   - `DATABASE_URL_MIGRATIONS`: the session pooler, port 5432 (the same value as in `web/.env`).
4. In `ai/`, create LangGraph's checkpoint tables and test them through the transaction pooler:

   ```sh
   uv run python -m shortlist_ai.setup_db --check
   ```

   It should print two lines: `Checkpoint tables ready (…:5432).` and `Checkpoint round trip works through …:6543.` Running it again is safe.
5. Start both services, each in its own terminal:
   - in `ai/`: `uv run uvicorn shortlist_ai.app:app --port 8001 --loop asyncio:SelectorEventLoop`. On Windows the `--loop` flag is required: psycopg's async mode can't use Windows' default event loop, and the run fails with `Psycopg cannot use the 'ProactorEventLoop'`;
   - in `web/`: `uv run python manage.py runserver`.
6. Open http://localhost:8000 → **Jobs** (top bar) → **Add a job**.
7. Paste the text of a real job post you'd consider → **Save the job**. A Greenhouse, Lever, Ashby, Workday, Workable or ADP Workforce Now link works too, and most company career pages. LinkedIn and Naukri links ask you to paste the text instead; that's intended.
8. On the job page, **What the job asks for** fills in after a few seconds. Check:
   - the role, company, location and years;
   - the must-haves and nice-to-haves (do they match the post?);
   - any deal-breakers (for example "Asks for 4+ years; you have 1.").
9. Under **Your fit**, click **Check my fit**. The steps appear one by one:
   - if there's a deal-breaker, it stops and asks "… Prepare anyway?". Answer **Yes, continue** or **No, stop here**. Both keep the fit report;
   - the report shows a score out of 100 and each requirement marked Proven, Partly or Missing, with the evidence it was matched to.
10. Reload the page while a check is running. It should carry on, showing new steps every 1.5 s.

With `LLM_MODE=fake`, the AI returns a fixed, fictional job (Northwind Labs) and fit report, so you can click through without a key.

### B. Dev site (Vercel)

1. In **`shortlist-ai-<x>`** → **Settings** → **Environment Variables**, add `DATABASE_URL_MIGRATIONS` = the session-pooler URL (port 5432) and tick all three environments. The ai build now runs `python -m shortlist_ai.setup_db`, which needs it; without it the build stops with a message naming the variable.
2. Redeploy both projects: **Deployments** → the latest → **⋯** → **Redeploy**. Redeploy `shortlist-<x>` first, because its build runs `migrate`.
3. In the ai deployment's **Build Logs**, look for `Checkpoint tables ready`.
4. On the dev site, repeat steps A6–A10.

### C. Check the Supabase hardening

In Supabase, open **SQL Editor** → **New query** and run:

```sql
select has_table_privilege('anon', 'public.runs', 'select') as runs,
       has_table_privilege('anon', 'public.jobs', 'select') as jobs,
       has_table_privilege('anon', 'public.checkpoints', 'select') as checkpoints;
```

All three must be `false`.

### D. Send me

- whether steps A4 and A6–A10 worked, and how long **Check my fit** took from click to score;
- for one real job: whether the must-haves matched the post, and whether any requirement was marked Proven with evidence that doesn't really prove it (or Missing when you do have it);
- on the dev site: whether the steps appeared one by one, or all at once at the end. All at once means Vercel buffered the stream; the page still works, but I'll need to look at it.

Don't send the job text if it's from a private posting.

---

## 5. The tailored resume (Block 4)

Since Block 9 every account gets a tailored resume (2 free runs, then their own Gemini key). Until then only `ADMIN_EMAILS` accounts did, behind `TAILORING_ADMINS_ONLY`, which is gone now (section 10).

### A. Locally

1. Pull `main`, then run `uv sync` in both `web/` and `ai/`. This block adds typst (the PDF engine, with its fonts built in), pypdf, PyYAML and cryptography to ai.
2. In `web/`, run `uv run python manage.py migrate`. This creates `resume_versions` and removes Supabase's `anon`/`authenticated` access to it.
3. Environment values:
   - **Both** `web/.env` and `ai/.env`: the four storage values from section 1C step 6, plus the bucket:
     - `STORAGE_S3_ENDPOINT`
     - `STORAGE_S3_REGION`
     - `STORAGE_S3_ACCESS_KEY_ID`
     - `STORAGE_S3_SECRET_ACCESS_KEY`
     - `STORAGE_BUCKET=pdfs`

     If a file has no `STORAGE_S3_*` lines, copy them from its `.env.example`.
   - `ai/.env`: `FIELD_ENCRYPTION_KEYS`, the same value as in `web/.env`. It puts your phone number on the PDF; without it the phone is left off.
   - `web/.env`: `ADMIN_EMAILS` = your Google email. Staff status follows this list at sign-in, so sign out and back in after changing it.
4. Start both services as in section 4A step 5.
5. Open a job you've already checked → **Check again**. After the fit report, new steps appear:
   - "Writing your tailored resume…";
   - "Checking every line against your evidence…";
   - "The resume covers N of M proven must-haves.";
   - "Your tailored resume is ready to review."
6. The review opens under the steps. For each line you see:
   - the words we changed, marked (struck-through red: removed; green: added);
   - the evidence it rests on, as grey chips;
   - **Keep**, **Use my original** (reworded lines only), **Edit** and **Remove**.
7. Test the safety check: choose **Edit** on any line and add a tool you've never used (for example "with Kafka") → **Approve and make the PDF**. The review comes back with "Not found in your sources: …" and a box to tick. Tick it → **Approve and make the PDF** again.
8. Wait for "Your one-page PDF is ready." A **Your tailored resume** card appears:
   - **Download PDF** opens the PDF in a new tab. The link it uses works for 60 seconds only;
   - **Copy** copies the share link. Open it in a private window: the PDF opens without signing in;
   - **Revoke link** → **OK**. Reload the private window: it shows "Page not found".
9. Check the PDF: one page; your name, email, phone, city and links at the top; and no number or tool that isn't in your own resume.

With `LLM_MODE=fake`, the one reworded line in the fixed reply is about a fictional ledger API. On your profile the checks reject it, so your original line comes back with a note ("We kept your original line: …"). That's the checks working.

### B. Dev site (Vercel)

1. In **`shortlist-<x>`** (web) → **Settings** → **Environment Variables**, add these five, ticking all three environments:
   - `STORAGE_S3_ENDPOINT`
   - `STORAGE_S3_REGION`
   - `STORAGE_S3_ACCESS_KEY_ID`
   - `STORAGE_S3_SECRET_ACCESS_KEY`
   - `STORAGE_BUCKET` = `pdfs`
2. In **`shortlist-ai-<x>`** (ai), add the same five. `FIELD_ENCRYPTION_KEYS` is already there from section 2B.
3. Redeploy `shortlist-<x>` first (its build runs `migrate`), then `shortlist-ai-<x>`: **Deployments** → the latest → **⋯** → **Redeploy**.
4. If the ai build fails with a size error, stop and tell me. The typst package adds about 28 MB; Vercel's limit for a Python function is 500 MB.
5. On the dev site, with `LLM_MODE=real`, repeat steps A5–A9 on a real job.

### C. Check the hardening

1. In Supabase, open **SQL Editor** → **New query** and run:

   ```sql
   select has_table_privilege('anon', 'public.resume_versions', 'select') as resume_versions;
   ```

   It must be `false`.
2. Go to **Storage** → **Files**. The `pdfs` bucket must not have a **Public** tag. Your PDF is in a folder named after your user id.

### D. Send me

- whether steps A5–A9 worked;
- how long it took from **Check again** to the review, and from **Approve** to the PDF;
- for one real job on the dev site: how many lines were reworded, and whether any reworded line claims something your original doesn't. Catching that is the checks' job, so this matters most;
- whether the PDF fits on one page and looks right. A screenshot only if you're happy to share it;
- whether the share link opened in a private window, and showed "Page not found" after **Revoke link**.

---

## 6. Messages (Block 5)

After you approve a resume, Shortlist writes a LinkedIn connection note, a referral request and a cold email for that job. It never sends anything. Like tailored resumes, this is for `ADMIN_EMAILS` accounts only until trials arrive (Block 9), and so are application answers.

### A. Locally

1. Pull `main`, then run `uv sync` in both `web/` and `ai/`. No new packages this time.
2. In `web/`, run `uv run python manage.py migrate`. This creates `outreach_drafts` and removes Supabase's `anon`/`authenticated` access to it.
3. No new environment values.
4. Start both services as in section 4A step 5.
5. Click **Settings** in the top bar.
   - **Your one-line brief** is filled in from your profile, for example "Ex-SDE Intern @UKG | Open-source contributor @apple". Check that every part is true. Leave it empty and click **Save** to have it written again.
   - Tick **I have LinkedIn Premium** only if you have it: it raises the note limit from 200 to 300 characters.
   - The five templates show the defaults. To test the check, type `{compnay}` in **LinkedIn connection note** → **Save**. A red message names `{compnay}` and lists what you can use. Click **Reset templates to the defaults** → **OK**.
6. Open a job → **Check again** → review → **Approve and make the PDF**. After "Your one-page PDF is ready." two new steps appear:
   - "Writing your messages…";
   - "Your connection note, referral request and cold email are ready."
7. A **Your messages** card appears under your resume:
   - **LinkedIn connection note**: starts "Hi there", with a counter (at most 200, or 300 with Premium). If it had to be shortened, a line says what was left out. The yellow box is LinkedIn's 5-notes-a-month warning.
   - **Referral request**: with the job link and your resume's share link. With no job ID in the post, there's no "(Job ID: …)".
   - **Cold email**: a subject, then the email with a word counter (at most 120). The second sentence is the "why me" line. If there isn't one, a grey line says why.
   - Click **Copy note**: a "Copied." toast appears at the bottom.
   - Click **Open in Gmail**: Gmail opens a new email with the subject and text filled in, and no recipient. **Don't send it.** Close the draft or delete it.
8. Make the window narrow (or open the page on your phone): **Copy subject and email** and **Open in mail app** appear.
9. Under **Application answers**, paste three questions, one per line:
   - one your resume covers, for example "Describe a backend API you built.";
   - a motivation question with a limit, for example "Why do you want to join us? (150 words)";
   - one only you can answer, for example "What's your notice period?".

   Click **Draft answers**. The first gets an answer of at most 80 words, with a **Copy answer** button. The second gets an answer that links what the job post says to your own work, with a counter out of 150 words. The third says "You haven't shown this anywhere — answer yourself or add a note to your profile."

With `LLM_MODE=fake`, the "why me" line is a fixed sentence, and only the first question gets an answer.

### B. Dev site (Vercel)

1. No new environment variables.
2. Redeploy `shortlist-<x>` first (its build runs `migrate`), then `shortlist-ai-<x>`.
3. On the dev site, with `LLM_MODE=real`, repeat steps A5–A9 on a real job.

### C. Check the hardening

In Supabase, open **SQL Editor** → **New query** and run:

```sql
select has_table_privilege('anon', 'public.outreach_drafts', 'select') as outreach_drafts;
```

It must be `false`.

### D. Send me

- whether steps A5–A9 worked;
- the brief Shortlist wrote for you, and whether every part of it is true;
- for one real job on the dev site:
  - the connection note's length, and what was left out to fit;
  - the "why me" line, and whether it says anything your resume doesn't. This matters most;
  - whether **Open in Gmail** opened a filled-in draft;
- the two answers: whether the first is accurate and the second was flagged.

---

## 7. People who could refer you (Block 6, PDL removed 2026-12-08)

Block 6 first found people with each user's own People Data Labs (PDL) key. PDL, like Hunter, refuses personal and college email addresses at sign-up, so students couldn't get a key. On 2026-12-08 both were removed for good: people search runs on Exa (section 17) and work emails come from public pages (section 8). Shortlist never contacts anyone: you open their LinkedIn and connect yourself.

### A. What the removal does when it deploys

The web build runs `migrate`, which:
- deletes the PDL and Hunter keys saved on Shortlist (`api_credentials` rows with provider `pdl` or `hunter`). The keys still work at PDL and Hunter; only Shortlist's encrypted copies go;
- drops `provider_usage` (PDL's monthly credit counts), the PDL-only columns (`jobs.company_linkedin_url`, `profiles.college_canonical`, `profiles.college_linkedin_url`, `referrer_candidates.job_last_verified`, `referrer_searches.credits_used`) and the PDL and Hunter counts on `/status`;
- keeps the work addresses Hunter found, as the closest kind Shortlist still has: a person's becomes **Likely**, an HR one an inbox on the Email HR card. Hunter's "doesn't exist" check goes, so an address it said doesn't exist is deleted with the email written to it, unless you'd marked it sent;
- keeps the people PDL found. They go with the usual 30-day clean-up like anyone else.

### B. Check it

1. **Settings** → **Your keys** lists only **Gemini** and **Exa**. Nothing mentions People Data Labs or Hunter.
2. `/keys/pdl` and `/keys/hunter` are 404 pages.
3. A job whose people were found before still shows them. With searches left (or your own Exa key), **Find more people** works; without, the card says "Add your free Exa key to find more people at <company>".

### C. Check the hardening

In Supabase, open **SQL Editor** → **New query** and run:

```sql
select has_table_privilege('anon', 'public.api_credentials', 'select') as keys,
       has_table_privilege('anon', 'public.referrer_candidates', 'select') as people;
select provider, last4, left(ciphertext, 6) as starts_with from api_credentials;
```

The first two must be `false`. `provider` is only `gemini` or `exa`, and `starts_with` must be `gAAAAA` (an encrypted Fernet token), never the start of a key.

---

## 8. Work emails, without a key (Block 7, redone 2026-12-08)

Hunter, like PDL, refuses personal and college email addresses at sign-up, so students couldn't get a key; both are gone (section 7). Shortlist finds work emails itself, from public sources only, with no key from the user. It never sends anything: **Open in Gmail** opens a filled-in draft and you press Send.

**Find their work emails** (referrers card) and **Find HR emails at <company>** (Email HR card) run the same lookup, which fills in both cards:

1. **The company's email domain:** the one saved on the job by an earlier lookup, else an address or link in the job post, else the job post's own site, else what an earlier lookup found for the same company name, else one Exa company search (about $0.007).
2. **Public addresses at that domain, all at once (about 15 seconds at most):**
   - the company's own pages (home, contact, careers, about, team, privacy, `security.txt`), including addresses Cloudflare hides from scrapers;
   - pages anywhere that mention `@domain` (one Exa search with page text, about $0.017), except pages on GitHub;
   - Google's public DNS: whether the domain takes email at all (an MX record).
3. **What each person gets:**
   - **Public**: an address published with their name, or one that fits their whole name ("meera.iyer@"). It links to where it was seen.
   - **Likely**: if at least 2 public addresses agree on a pattern, and they're at least 60% of them, the pattern applied to their name ("northwind.example addresses look like firstname.lastname@… (3 of 3 public ones)"). The card says nobody checked it, so it can bounce. No guess if the domain takes no email.
   - Nothing, and the card says so: use LinkedIn.
4. **The Email HR card** gets the hiring inboxes the company publishes (careers@, jobs@, an address in the job post first), or its general ones (hello@) if it has none. Recruiters' own addresses are on the referrers card, under Recruiters and HR.

What the sources said about a domain is kept 7 days (`company_mail`) and shared, because it's public: a second lookup for the same company, by anyone, costs nothing. The Exa part counts against `EXA_MONTHLY_BUDGET_USD` with people searches (a `referrer_searches` row with `steps.kind = "emails"`). Each user gets 10 lookups a day (admins: no limit). Only the company's name and domain leave Shortlist, never a person's name. The AI service writes each email from an id and a first name ("Hi there" for an inbox), never the address.

### A. Check it

1. Open a job whose people you found. The referrers card says **Rather email them?** with **Find their work emails** and "Free · 10 left today". The Email HR card has **Find HR emails at <company>**. Nothing mentions Hunter, and `/keys/hunter` is a 404.
2. Click **Find their work emails**. Within about 20 seconds a line says what was found ("Found 1 inbox the company publishes and 2 people's own public address at …", and if there's a pattern, how many people have a likely address).
   - Each person with an address shows it with **Public** or **Likely**, why ("Published on coderabbit.ai/careers · See it", or the pattern and its count) and **Copy address**. A moment later each has **Email to <first name>**.
   - The Email HR card below changed too.
3. Vercel → web → **Logs**: one line per lookup, `email lookup site=N web=N mx=True cost=0.0240`. Counts only, never an address or a name.
4. Click **Find their work emails** on another job at the same company: it's instant (from the 7-day cache), and costs nothing.

### B. When it goes wrong

- **"We couldn't tell which website is <company>'s"**: no domain from the post, an earlier lookup or Exa. A job post that names the company's site or an address there fixes it.
- **"<domain> doesn't seem to take email"**: no MX record. Nothing is guessed.
- **"We found no addresses at <domain> for these people…"**: the company publishes few addresses. Use LinkedIn.
- **Why not GitHub?** GitHub's Acceptable Use Policies and API terms forbid using information from GitHub "for the purposes of sending unsolicited emails to users", whether scraped or through the API. So the finder never reads commits or GitHub pages, and no GitHub token is needed for it. (`GITHUB_TOKEN` is only for importing a user's own public work.)
- **A likely address bounces**: Gmail tells you within minutes. The pattern was wrong for that person; write to them on LinkedIn.

---

## 9. The tracker, follow-ups and background work (Block 8)

After you apply for a job, press **I applied** on its page. Shortlist then asks on day 5 whether they replied, has a follow-up ready on days 7 and 14 for the people you emailed or asked for a referral, and marks it "No response" on day 21. **Stats** shows which channels get callbacks. Nothing is sent for you: follow-ups are drafts you send yourself. On the dev site the daily run and the nightly clean-up are QStash schedules, on EarlyBird's Upstash account.

### A. Locally

1. Pull `main`, then run `uv sync` in `web/` (new package: `qstash`) and in `ai/`.
2. In `web/`, run `uv run python manage.py migrate`. This creates `applications`, `application_events`, `notifications`, `task_results` and `qstash_usage_daily`, adds `sent_at` to `email_contacts`, and removes Supabase's `anon`/`authenticated` access to the new tables.
3. Keep `TASKS_BACKEND=immediate` in `web/.env`: QStash can't call your laptop. Restart both services (the AI service has a new follow-up endpoint).
4. Open a job you found people for (sections 7–8).
   - On one person, click **Request sent**, then **Accepted**. On another, click **Request sent** only.
   - On an email you've really sent, click **I sent it**.
   - The new **Track it** card has **Applied on their site**, **Asked for a referral** and **Emailed someone**, with the last two ticked for you. Click **I applied**.
   - Expected: "Tracked. On <day> we'll ask whether <company> replied."
5. Click **Applications** in the header → the job. The history lists the request, the email and "Applied", each with its date.
6. Walk the plan with a pretend clock. Work out the dates from the day you applied: if that was 7 Dec, day 5 is 12 Dec, day 7 is 14 Dec, day 14 is 21 Dec and day 21 is 28 Dec. In `web/`, run each line in turn, with your dates:
   ```sh
   uv run python manage.py run_followups --now 2026-12-12T10:15+05:30
   uv run python manage.py run_followups --now 2026-12-14T10:15+05:30
   uv run python manage.py run_followups --now 2026-12-21T10:15+05:30
   uv run python manage.py run_followups --now 2026-12-28T10:15+05:30
   ```
   Each prints "Done 1". After each one, reload the site:
   - **Day 5:** the bell shows 1. The notification "Any reply from <company>…" opens a page with three big buttons. Don't tap one yet.
   - **Day 7:** "Your follow-up for <company> is ready to send." The application page shows a follow-up email to the person you emailed (Open in Gmail, addressed to them, "Re:" + your first subject) and a LinkedIn message to the person you marked **Accepted**. The model writes it (on your own Gemini key, or on Shortlist's while today's budget lasts); otherwise it's your follow-up template.
   - **Day 14:** the last follow-ups, marked "Last one", replace the first.
   - **Day 21:** the status is **No response**. The notification says how many connection requests are still pending, and the page lists them with **Open LinkedIn ↗** so you can withdraw them.
7. On a follow-up, click **I sent it** (don't send to a real person just to test). It shows **Sent**, and the history gets "Sent a follow-up".
8. Click **Reopen** (day 21 has passed, so no steps are left; reopened earlier, they pick up at the next one), then **Interview**: the status changes and **Stats** counts a callback. The day-5 page's **Yes, they replied** does the same in one tap.
9. Click **Stats**: applications and callbacks per channel, the callback rate, the median days to a reply, and "Small sample" under 20 applications.

### B. QStash for the dev site (you do this)

1. Sign in to <https://console.upstash.com> with the account EarlyBird uses → **QStash**. Copy `QSTASH_URL`, `QSTASH_TOKEN`, `QSTASH_CURRENT_SIGNING_KEY` and `QSTASH_NEXT_SIGNING_KEY`.
   - Stay on the free plan. If anything asks for a card or an upgrade, **stop** and tell me.
   - Paste these only into Vercel and your own `web/.env`.
2. In Vercel → **`shortlist-<x>`** → **Settings** → **Environment Variables**, add the four values and `TASKS_BACKEND` = `qstash`. Tick all three environments, as before (Block 11 swaps Production to prod values). Leave `QSTASH_DAILY_BUDGET` unset (it's 250).
   - Check that `WEB_BASE_URL` is `https://shortlist-<x>.vercel.app`. QStash signs that exact URL, so a different one makes every call fail with 401.
3. Redeploy `shortlist-<x>` first (its build runs `migrate`), then `shortlist-ai-<x>`.
4. Create the two schedules. Put `QSTASH_TOKEN` (and `QSTASH_URL`) in your local `web/.env`; with `TASKS_BACKEND=immediate` they change nothing locally. Then in `web/`, PowerShell:
   ```powershell
   $env:WEB_BASE_URL = "https://shortlist-<x>.vercel.app"
   uv run python manage.py setup_schedules --dry-run
   uv run python manage.py setup_schedules
   Remove-Item Env:WEB_BASE_URL
   ```
   (Git Bash: `WEB_BASE_URL=https://shortlist-<x>.vercel.app uv run python manage.py setup_schedules`.)
   - Expected: `✓ shortlist-daily-followups` and `✓ shortlist-maintenance`. Running it again updates them; it never touches EarlyBird's schedules.
   - In the Upstash console → **QStash** → **Schedules**, both appear with `CRON_TZ=Asia/Kolkata` at 10:15 and 03:45, next to EarlyBird's.
5. Test one delivery now. In `web/`, PowerShell (this uses the dev database from your `.env`):
   ```powershell
   $env:WEB_BASE_URL = "https://shortlist-<x>.vercel.app"; $env:TASKS_BACKEND = "qstash"
   uv run python manage.py shell -c "from shortlist.tasks.maintenance import maintenance; print(maintenance.enqueue().id)"
   Remove-Item Env:WEB_BASE_URL, Env:TASKS_BACKEND
   ```
   Within a minute, Upstash's **QStash** → **Logs** shows a delivery to `/internal/tasks/run` with status 200. If it shows 401 with a Vercel login page, the site has Vercel's Deployment Protection on: tell me.
6. The next morning, in Supabase's **SQL Editor**:
   ```sql
   select task_path, status, attempts, error, enqueued_at from task_results order by enqueued_at desc limit 5;
   select * from qstash_usage_daily order by day desc limit 3;
   ```
   Expected: `daily_followups` and `maintenance` rows with `SUCCESSFUL`, and a few messages a day.

### C. Check the hardening

In Supabase's **SQL Editor**, run:

```sql
select has_table_privilege('anon', 'public.applications', 'select') as apps,
       has_table_privilege('anon', 'public.notifications', 'select') as notes,
       has_table_privilege('anon', 'public.task_results', 'select') as tasks;
```

All three must be `false`. Then, without signing in, `curl -X POST https://shortlist-<x>.vercel.app/internal/tasks/run` must answer 401.

### D. Send me

- the dates you used and what each `run_followups` showed (the notification texts, and whether the follow-ups greeted the right first names);
- whether a follow-up email opened in Gmail addressed to the person, with the "Re:" subject;
- the `setup_schedules` output, and the status QStash's logs showed for the test delivery;
- the `task_results` rows from step B6 the next morning;
- anything that looked wrong.

---

## 10. Free runs, your own Gemini key and privacy (Block 9)

Every account now gets **2 free runs** on Shortlist's Gemini key, and the job page says how many are left. A free run is used up when your tailored resume reaches the review screen; a run that fails, or that you stop at a deal-breaker question, gives it back. After that, the page asks for your own free Gemini key and every run uses it. Accounts in `ADMIN_EMAILS` have no free-run limit but share Shortlist's daily budget (400 model calls and 800 embedding requests per day, Pacific time). The footer has a **Privacy** page with **Download my data** and **Delete everything**.

### A. Locally

1. Pull `main`, then run `uv sync` in `web/` and in `ai/`.
2. In `web/`, run `uv run python manage.py migrate`. This creates `llm_usage_daily` and removes Supabase's `anon`/`authenticated` access to it.
3. In `ai/.env`, delete the line `TAILORING_ADMINS_ONLY=true` (it's ignored now). Leave the four budget values out, or copy them from `ai/.env.example`. If you change one, change it in `web/.env` too.
4. Restart both services.
5. **Free runs.** In a private window, sign in with a **second Google account that isn't in `ADMIN_EMAILS`**. Upload a resume, confirm it and add a job.
   - The job page says "2 free runs left." Click **Check my fit** and go on to the review screen. Reload: "1 free run left."
   - Run it again on another job. When it reaches the review: no free runs are left. The page says "You've used your 2 free runs…" with **Add your free Gemini key (2 minutes)**, and **Check again** is gone.
   - In Supabase's **SQL Editor**, give that account its runs back to keep testing (put in its email):
     ```sql
     update profiles set trial_runs_left = 2
     where user_id = (select id from accounts_user where email = 'second-account@example.com');
     ```
6. **Your own Gemini key.** This is the part I couldn't check: I have no key, so I've never seen Google's answer to a good one.
   - Use a key from a **different Google Cloud project** than Shortlist's own `GEMINI_API_KEY` (free limits are per project). The easiest: the second Google account's own AI Studio.
   - On the second account, open a job → **Add your free Gemini key (2 minutes)**. Follow the 4 steps: **Open Google AI Studio ↗** → sign in → **Get API key** → **Create API key** → copy it → paste it → **Test and save**.
     - **Don't** turn on billing, and don't pick any "set up billing" option. The free tier needs none.
     - If AI Studio shows "Restrict key", click **Add restrictions** → **Restrict to Gemini API only** → **Restrict key**, then copy the key.
   - Expected: "✓ Connected to Gemini.", then back on the job page: "Runs use your own Gemini key." Click **Check again**: it runs even with 0 free runs left.
   - Locally with `LLM_MODE=fake`, the key test still calls Google for real, but runs use the fake model. To see your key do the work, set `LLM_MODE=real` in `ai/.env`.
   - Then in AI Studio, **delete** that key and click **Check again** (with `LLM_MODE=real`). Expected: "Your Gemini key stopped working. Add it again (2 minutes) to keep going." The key screen says "Your key stopped working".
7. **Today's budget.** Set `APP_DAILY_LLM_BUDGET=5` in **both** `web/.env` and `ai/.env`, restart, and open a job on a third account (or on the second, after deleting its key on the key screen). Expected: "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again after 1:30 pm IST." Put it back to `400`.
8. **Privacy.** Click **Privacy** in the footer.
   - **Download my data** saves `shortlist-export-<date>.json`. Open it: your profile, evidence, jobs and resumes are there. Key values aren't (only their last 4 characters).
   - With the **second** account: **Delete everything…** → type `delete` → **Delete everything and sign me out**. You're signed out. In Supabase **Storage** → `pdfs`, that account's folder (its user id) is gone. Signing in again makes a brand-new account with 2 free runs.

### B. Dev site (Vercel)

1. In **`shortlist-ai-<x>`** → **Settings** → **Environment Variables**, delete `TAILORING_ADMINS_ONLY`. The four budget values can stay unset (the defaults are right). If you set any, set the same in **`shortlist-<x>`**.
2. Redeploy `shortlist-<x>` first (its build runs `migrate`), then `shortlist-ai-<x>`.
3. Repeat A5, A6 and A8 on the dev site (`LLM_MODE=real` there).

### C. Check the hardening

In Supabase's **SQL Editor**:

```sql
select has_table_privilege('anon', 'public.llm_usage_daily', 'select') as usage;
```

It must be `false`.

### D. The key screens' steps (text, no screenshots)

Since 2026-12-09 the key screens are text only: the screenshots read as clutter, so they were removed (`web/static/img/keys/` is gone). Each step names the buttons on the provider's page in [brackets], which show as small key-caps. If AI Studio or Exa rename a button or move a page, update the words in `web/shortlist/keys/guides.py`. Each answer under **If something goes wrong** links to the provider's own docs page (Google AI Studio docs or Exa docs). Open those links once in a while: when a link stops pointing at the right section, change it in the same file.

### E. Send me

- whether **Test and save** said "✓ Connected to Gemini." (or the exact message if not), and whether the deleted key gave "stopped working";
- the free-run counts you saw after each run (2 → 1 → 0), and whether a run you stopped with **No** gave its run back;
- whether **Delete everything** removed the account's PDF folder in Storage;
- anything that looked wrong.

---

## 11. EarlyBird (Block 10)

With EarlyBird connected, its job alerts land in your Shortlist **Jobs** inbox with EarlyBird's match score, every Shortlist notification also reaches you on EarlyBird's Telegram bot, and (if you turn it on) strong matches are prepared for you in the background, up to 3 a day, on your own Gemini key. All of it stays hidden and idle while `EARLYBIRD_ENABLED` is off. Nothing is sent on your behalf: notifications go to you only.

The Shortlist side is built and tested. The EarlyBird side (a link command, a notify endpoint and the **Prepare in Shortlist ↗** button) is a prompt for you to run in the EarlyBird repo: I didn't change EarlyBird.

### A. The EarlyBird side (you do this)

1. Make the shared secret. In `web/`, run:
   ```sh
   uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
   Keep it in your password manager. It goes in exactly three places: EarlyBird's `SHORTLIST_SHARED_SECRET`, Shortlist's `EARLYBIRD_SHARED_SECRET` in Vercel, and your own `web/.env`.
2. Open a Claude Code session in the **EarlyBird** repo and paste everything below the line in [`docs/earlybird-appendix-a.md`](earlybird-appendix-a.md). It has the exact contract Shortlist implements, including the HMAC test vectors both sides check. Review its pull request and merge it.
3. Where EarlyBird runs, set:
   - `SHORTLIST_BASE_URL` = `https://shortlist-<x>.vercel.app` (no trailing slash)
   - `SHORTLIST_SHARED_SECRET` = the secret from step 1
   - `SHORTLIST_LINK_TEMPLATE` = `https://shortlist-<x>.vercel.app/eb/{postingId}`

   Redeploy EarlyBird.

### B. Locally

1. Pull `main`, then run `uv sync` in `web/` (new package: `confluent-kafka`) and in `ai/` (new package: `qstash`).
2. In `web/`, run `uv run python manage.py migrate`. This creates `earlybird_links`, `link_codes`, `processed_events`, `pending_alerts`, `dead_letters`, `earlybird_auto_prepares` and `earlybird_consumer_state`, and removes Supabase's `anon`/`authenticated` access to them.
3. In `web/.env`:
   - `EARLYBIRD_ENABLED=true`
   - `EARLYBIRD_BASE_URL` = EarlyBird's public URL, `EARLYBIRD_SHARED_SECRET` = the secret, `EARLYBIRD_BOT_USERNAME` = the bot's username without `@`
   - Copy every `KAFKA_*` value from EarlyBird's own environment: the names and meanings are the same. PEM values can stay on one line with literal `\n`, as EarlyBird keeps them.
   - **`KAFKA_GROUP_ID=shortlist-local`**, so your laptop doesn't take messages meant for the dev site. Each group gets every message.
4. Restart web. **Settings** now has an **EarlyBird** card. Click **Connect EarlyBird**: it shows an 8-character code, **Open EarlyBird in Telegram ↗** and the code's expiry time.
   - EarlyBird can't reach your laptop, so link with a signed request instead. Put the code, and your EarlyBird user id (the `userId` EarlyBird puts in your alerts), in this and run it in `web/` (PowerShell):
     ```powershell
     @'
     import json, time, httpx
     from django.conf import settings
     from shortlist.integrations.earlybird.signing import HEADER, sign
     body = json.dumps({"code": "PUT-CODE-HERE", "earlybirdUserId": 12345}).encode()
     headers = {HEADER: sign(body, settings.EARLYBIRD_SHARED_SECRET, int(time.time())), "Content-Type": "application/json"}
     print(httpx.post("http://localhost:8000/internal/earlybird/link", content=body, headers=headers).text)
     '@ | uv run python manage.py shell
     ```
     Expected: `{"status": "linked"}`. Click **I've connected it**: the card shows **✓ Connected**. The same code again gives 404.
5. Read EarlyBird's Kafka once. In `web/`:
   ```sh
   uv run python manage.py shell -c "from shortlist.integrations.earlybird.consumer import tick; print(tick())"
   ```
   - The first tick prints `{}`: a new group starts at the end of each topic (no history), and that position is saved.
   - After EarlyBird's next poll finds jobs, run it again. Expected, for example: `{'messages': 6, 'job': 5, 'linked': 1, 'auto_off': 1}`. `job` is a new posting, `linked` an alert that reached your inbox, `not_linked` an alert for someone else. `dead_letter` means a message couldn't be read: send me the `dead_letters` row (section E).
   - If it prints `{'unreachable': 1}`, the laptop can't reach Kafka: check the `KAFKA_*` values against EarlyBird's.
6. **Jobs** shows the alert with an **EarlyBird · <score>** pill. Open `http://localhost:8000/eb/<a posting id from that alert>`: it opens the job. A posting id Shortlist hasn't read yet shows "This job is on its way".
7. **Telegram.** If your EarlyBird deploy already has the Appendix A changes, any Shortlist notification now also reaches the bot. To send yourself one (PowerShell, in `web/`):
   ```powershell
   uv run python manage.py shell -c "from shortlist.accounts.models import User; from shortlist.tracker import notify; notify.send(User.objects.get(email='you@example.com').id, 'test', 'Test from Shortlist', '/jobs')"
   ```
   Expected: the bot sends "Test from Shortlist" with an **Open in Shortlist** button.
8. Keep `KAFKA_GROUP_ID=shortlist-local` in your `.env`. Never use the dev site's group on the laptop: the two would split the messages between them.

### C. Dev site (Vercel)

1. In **`shortlist-<x>`** → **Settings** → **Environment Variables**, add `EARLYBIRD_ENABLED` = `true`, `EARLYBIRD_BASE_URL`, `EARLYBIRD_SHARED_SECRET`, `EARLYBIRD_BOT_USERNAME`, every `KAFKA_*` value from EarlyBird, and **`KAFKA_GROUP_ID` = `shortlist-dev`**. (Prod gets the default group `shortlist` in Block 11; dev and prod then each see every alert.)
2. In **`shortlist-ai-<x>`**, add:
   - `AI_BASE_URL` = `https://shortlist-ai-<x>.vercel.app` (exactly; QStash signs this URL, so a different one makes every background run fail with 401)
   - `QSTASH_CURRENT_SIGNING_KEY` and `QSTASH_NEXT_SIGNING_KEY`: the same values as web's (section 9B)
3. Redeploy `shortlist-<x>` first (its build runs `migrate`), then `shortlist-ai-<x>`.
4. Create the consumer's schedule. With `EARLYBIRD_ENABLED=true` in your local `web/.env`, in `web/`, PowerShell:
   ```powershell
   $env:WEB_BASE_URL = "https://shortlist-<x>.vercel.app"
   uv run python manage.py setup_schedules
   Remove-Item Env:WEB_BASE_URL
   ```
   Expected: `✓ shortlist-daily-followups`, `✓ shortlist-maintenance` and `✓ shortlist-consume-earlybird` (every 15 minutes, no retries). With `EARLYBIRD_ENABLED` off it says the consumer was skipped.
5. Link for real: on the dev site, **Settings** → **EarlyBird** → **Connect EarlyBird** → **Open EarlyBird in Telegram ↗** → **Start**. The bot answers "Connected to Shortlist ✅". Back in Shortlist, **I've connected it** → **✓ Connected**.
6. Wait for an alert (at most 15 minutes after EarlyBird sends it). It's in **Jobs** with its score. On the alert in Telegram, **Prepare in Shortlist ↗** opens it.
7. **Auto-prepare** (needs your own Gemini key, section 10): in the EarlyBird card, tick **Prepare strong matches for me**, set the minimum score (say 75) and **Save**. The next alert at or above it:
   - shows **Preparing…** in **Jobs**;
   - within a few minutes, the bot sends "Ready to review: <role> at <company>…" (or "one question for you" if a deal-breaker needs your answer);
   - Upstash's **QStash** → **Logs** shows a delivery to `shortlist-ai-<x>…/internal/runs/<id>/execute` with 200, then the callback to `shortlist-<x>…/internal/earlybird/prepared/<id>` with 200.
   - At most 3 a day (IST). Free runs are never used for this.

### D. Check the hardening

In Supabase's **SQL Editor**:

```sql
select has_table_privilege('anon', 'public.earlybird_links', 'select') as links,
       has_table_privilege('anon', 'public.pending_alerts', 'select') as pending,
       has_table_privilege('anon', 'public.dead_letters', 'select') as dead;
```

All three must be `false`. Then, without signing in:
- `curl -X POST https://shortlist-<x>.vercel.app/internal/earlybird/link` must answer 401;
- `curl -X POST https://shortlist-ai-<x>.vercel.app/internal/runs/00000000-0000-0000-0000-000000000000/execute` must answer 401.

### E. Send me

- **Real messages:** 2–3 of each type (`jobs.discovered.v1`, `alerts.requested.v1`, `jobs.closed.v1`), from Aiven's console (the topic's messages view). Replace user ids, chat ids and anything personal with made-up values first; descriptions can be shortened. My fixtures come from EarlyBird's code, not from real messages, and these replace them.
- the output of each `tick()` you ran, and from the dev site:
  ```sql
  select failures, last_ok_at, last_error from earlybird_consumer_state;
  select topic, error, created_at from dead_letters order by created_at desc limit 5;
  ```
- what the bot answered to the link, and whether the test notification arrived with its button;
- for one auto-prepare: the QStash log statuses and the notification text;
- anything that looked wrong.

---

## 12. The practice link and production (Block 11)

The job page and the application page now have **Practice for this interview ↗**. It opens AI Mock Interview's new-interview page with the role, the company and the job's key skills filled in, plus the gaps your fit check found. When an application reaches **Interview**, the button becomes a card of its own on both pages. It's hidden while `PREP_LINK_TEMPLATE` is empty.

Then production: until now the Vercel projects used the dev accounts in every environment. This section gives **Production** its own Google client, Gemini key, Supabase project and secrets. `shortlist-<x>.vercel.app` keeps its address, so QStash's schedules, EarlyBird's `SHORTLIST_BASE_URL` and Google's redirect stay as they are. From then on, dev work happens locally.

### A. The practice button

1. In `web/.env`, set the same template EarlyBird uses:
   ```
   PREP_LINK_TEMPLATE=https://ai-mock-interview-dev2.vercel.app/dashboard/new?type=technical&role={title}&company={company}&skills={skills}
   ```
   If AI Mock Interview lives somewhere else now, use that address: the same value as EarlyBird's `PREP_LINK_TEMPLATE`.
2. Restart web and open a job. Under the title: **Practice for this interview ↗**. It opens AI Mock Interview with the role, company and skills filled in.
3. Mark that job **I applied**, then on its application page **Interview**. Both pages now show the green **Interview stage** card. After a fit check, it lists the gaps that go with the link.
4. In Vercel → **`shortlist-<x>`** → **Settings** → **Environment Variables**, add `PREP_LINK_TEMPLATE` with the same value, all three environments.
5. Open a Claude Code session in the **AI Mock Interview** repo and paste everything below the line in [`docs/ai-mock-interview-appendix-b.md`](ai-mock-interview-appendix-b.md). It adds the gaps (as editable focus areas) and a "Prepared from Shortlist" banner. Until then, the link already works: AI Mock Interview ignores the two new parameters.

### B. Production accounts (you do this; I can't create accounts)

Use the **prod** Google account for all of B. These are the steps of section 1, with prod names:

1. **Google Cloud** (section 1A): project `shortlist-prod`, consent screen **External**. On **Branding**, fill in **Application home page** `https://shortlist-<x>.vercel.app/` and **Application privacy policy link** `https://shortlist-<x>.vercel.app/privacy`, and add `shortlist-<x>.vercel.app` to **Authorized domains** → **Save**. Without the two links, **Audience** → **Publish app** stays greyed out (checked 2026-12-07). Then **Publish app** → **Confirm**. Client `Shortlist web (prod)`, redirect URI `https://shortlist-<x>.vercel.app/accounts/google/login/callback/`. Copy the client ID and secret.
2. **AI Studio** (section 1B): import `shortlist-prod`, verify it if asked (**never** the billing option), create an API key for it. Note the free limits on the rate-limit page for the same four models.
3. **Supabase** (section 1C), on a **separate Supabase account** signed up with the prod Google account. The account EarlyBird uses already has 2 projects. (If you never made `shortlist-dev`, its free slot is still open, and `shortlist-prod` can go on the account EarlyBird uses. That's how production was set up on 2026-12-07.)
   - Project `shortlist-prod`, region **Mumbai**, Data API **off**.
   - Turn on `vector`, add the private `pdfs` bucket and an S3 access key `shortlist-prod`.
   - Copy the transaction and session pooler URLs.
4. **New secrets for prod: never reuse dev's.** In `web/`, run each line and keep the output in your password manager:
   ```sh
   uv run python -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
   uv run python -c "import secrets; print(secrets.token_urlsafe(48))"   # AI_JWT_SECRET
   uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # FIELD_ENCRYPTION_KEYS
   ```
5. **GitHub import token** (section 1D step 3): a new fine-grained token `shortlist-prod-github-import`, public repositories, no permissions.

### C. Vercel: Production gets the prod values

In Vercel, a variable can have one value for **Production** and another for **Preview** and **Development**. For each variable below: open it → **Edit** → untick **Production** → **Save**. Then **Add** the same name with the prod value and **only Production** ticked. Everything not listed keeps one value for all three.

Vercel's **Add Environment Variable** form (checked 2026-12-07) asks for a **Type** first: **Secret** (the value can't be read back after saving) or **Config** (readable). Use Secret for keys, passwords, tokens and both database URLs; Config for addresses, `ADMIN_EMAILS`, `LLM_MODE` and the storage endpoint and region. Pasting `KEY=value` lines into the **Key** box fills one row per line.

**Going straight to production (no dev site on Vercel):** give every variable **Production only**. Previews then have no settings, so a pull request's preview build stops at "DATABASE_URL_MIGRATIONS is not set" and never touches the production database. A failed Vercel preview on a pull request is expected.

Since 2026-12-09 both `vercel.json` files turn previews off (`git.deploymentEnabled`: only `main` deploys), so pull requests show no Vercel check at all. Each project also builds only when its own folder changed since its last good deploy (`ignoreCommand`); otherwise Vercel lists that deploy as **Canceled**, which is expected. So after a merge that only touched `web/`, shortlist-ai keeps its previous build, and `/healthz` on the web project shows the last commit that changed `web/`. A redeploy of the same commit from the dashboard always builds.

**`shortlist-<x>` (web):**

| Variable | Production value |
|---|---|
| `DJANGO_SECRET_KEY`, `AI_JWT_SECRET`, `FIELD_ENCRYPTION_KEYS` | the new secrets from B4 |
| `DATABASE_URL`, `DATABASE_URL_MIGRATIONS` | prod's transaction and session pooler URLs |
| `STORAGE_S3_ENDPOINT`, `STORAGE_S3_REGION`, `STORAGE_S3_ACCESS_KEY_ID`, `STORAGE_S3_SECRET_ACCESS_KEY` | prod's |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | the prod client's |
| `GITHUB_TOKEN` | the prod token |
| `KAFKA_GROUP_ID` | `shortlist` (dev used `shortlist-dev`; the new group starts with new messages only) |

**`shortlist-ai-<x>` (ai):**

| Variable | Production value |
|---|---|
| `AI_JWT_SECRET`, `FIELD_ENCRYPTION_KEYS` | the same new secrets as web's Production |
| `DATABASE_URL`, `DATABASE_URL_MIGRATIONS` | prod's |
| `STORAGE_S3_*` (all four) | prod's |
| `GEMINI_API_KEY` | the prod project's key |

Keep as they are: `WEB_BASE_URL`, `AI_BASE_URL`, `WEB_ORIGIN`, `ADMIN_EMAILS`, `TASKS_BACKEND`, `QSTASH_*`, `EARLYBIRD_*`, the other `KAFKA_*`, `PREP_LINK_TEMPLATE` and `LLM_MODE=real`. QStash, Kafka and EarlyBird are EarlyBird's own services, shared on purpose.

### D. First production deploy

1. Redeploy **`shortlist-<x>`** first: its build runs `migrate` on the prod database. Then redeploy **`shortlist-ai-<x>`**: its build creates LangGraph's tables there. Vercel may first ask you to **Verify Your Identity** with a 6-digit code sent to the account's email; the redeploy starts once it's accepted (seen 2026-12-07).
2. Check:
   - `https://shortlist-<x>.vercel.app/healthz` → `"database": "ok"`;
   - `https://shortlist-ai-<x>.vercel.app/health` → `"llm_mode": "real"`.
3. Schedules: nothing to do, since the address didn't change. To be sure, run `setup_schedules` again as in section 11 C4. Expected: the same three ✓ lines.
4. The hardening checks of sections 3–11 (`has_table_privilege('anon', …)` → `false`) on the **prod** project's SQL Editor. One query covers every table:
   ```sql
   select table_name from information_schema.tables
   where table_schema = 'public' and has_table_privilege('anon', 'public.' || table_name, 'select');
   ```
   It must return **no rows**.

### E. Smoke test on production

On a phone, signed in with your own Google account. Your dev data isn't there: prod starts empty.

1. Sign in, upload your resume, confirm it.
2. Paste a job → **Check my fit** → review and approve → download the PDF and open its share link.
3. Find people, **Find their work emails**, **Open in Gmail** (don't send).
4. **I applied**. Then trigger the follow-up pass by hand against prod. In `web/`, PowerShell, with your day 5 (section 9 A6 shows how to count it):
   ```powershell
   $env:DATABASE_URL = "<prod transaction pooler URL>"
   uv run python manage.py run_followups --now 2026-12-12T10:15+05:30
   Remove-Item Env:DATABASE_URL
   ```
   A variable set in the shell wins over `web/.env`. Expected: "Done 1", and the site's bell shows "Any reply from <company>…".
5. **Settings → EarlyBird → Connect EarlyBird**, link it in Telegram, and wait for an alert with **Prepare in Shortlist ↗**.
6. **Practice for this interview ↗** opens AI Mock Interview.
7. In a private window, signed out, open the landing page and press **Try the demo** (section 14 A).

The dev Supabase project now gets no daily traffic and pauses after a week. That's fine: restore it from the dashboard when you work locally.

### F. Send me

- whether each smoke-test step worked (and the exact message of any that didn't);
- the free limits AI Studio shows for `shortlist-prod`;
- the hardening query's result (it should be empty);
- anything that looked wrong.

---

## 13. Evals, tracing, errors and /status (Block 12)

Four things arrived:

- **Evals**: 3 made-up candidates and 30 labelled job posts go through the real agent; a second model (Gemma) checks every claim against its evidence; thresholds decide pass or fail.
- **Langfuse**: one trace per run, with names, emails, phone numbers and links masked.
- **Sentry**: errors from both services, with no personal data.
- **`/status`**: one page for admins with today's budgets, EarlyBird's consumer, run failures and wait times, and Exa errors.

Each is off until its key is set, so nothing changes until you do the steps below. All are free with no card: Langfuse Hobby (50k units a month, 30 days of data) and Sentry Developer (5k errors a month, 1 user, 30 days).

### A. Evals in GitHub Actions

1. GitHub → the `shortlist` repo → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
   - Name `GEMINI_API_KEY`, value: the **dev** project's Gemini key (billing off). Never the prod key.
2. **Actions** → **Evals** → **Run workflow** → suite `quick` → **Run workflow**.
   - The quick suite is 10 jobs: about 80 model calls, 10 judge calls and some embeddings, roughly 10–15 minutes. They come out of the dev key's free daily requests.
   - Expected: a green check and, on the run's page, a summary table with every metric ✅. The full report is under **Artifacts**.
3. From then on, the quick suite runs on every pull request that touches `ai/`, and the full suite (30 jobs) every Sunday night. Without the secret those runs show "skipped" and pass.
4. If the evals and the dev site start running out of free requests on the same day: create a third free project in AI Studio (`shortlist-evals`, section 1B) and use its key for the secret instead. Each project has its own limits.

### B. Evals on your laptop

In `ai/`, PowerShell, with the dev key in `ai/.env` as `GEMINI_API_KEY`:

```powershell
$env:LLM_MODE = "real"
uv run python -m evals.run --suite quick
uv run python -m evals.run --only be-04 fe-01      # just these jobs
Remove-Item Env:LLM_MODE
```

Reports land in `ai/evals/reports/` (ignored by git). Exit code 0 means every threshold passed; 1 means one failed (the table says which); 2 means the key or `LLM_MODE` is missing.

To try it on your own resume without it ever entering the repo: copy `ai/evals/data/resumes.yaml` and `jobs.yaml` into `ai/evals/data/private/` (ignored by git), replace a candidate with yourself and some jobs with real posts, then add `--data evals/data/private`.

### C. Langfuse (you sign up; I can't create accounts)

1. Go to [cloud.langfuse.com](https://cloud.langfuse.com) → **Sign up** with the **prod** Google account. Pick the **EU** region unless you prefer US. Hobby is free, with no card.
2. Create an organization `shortlist` and a project `shortlist`.
3. **Project settings** → **API Keys** → **Create new API keys**. Copy the **public key** (`pk-lf-…`), the **secret key** (`sk-lf-…`, shown once) and the **host** it shows.
4. Vercel → **`shortlist-ai-<x>`** → **Settings** → **Environment Variables**, all three environments:
   - `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`;
   - `LANGFUSE_BASE_URL` = the host from step 3 (`https://cloud.langfuse.com` for EU, `https://us.cloud.langfuse.com` for US).
5. Redeploy `shortlist-ai-<x>`. Run one fit check on the site.
6. Langfuse → **Tracing**. Expected: a trace `application-run` with a span `run.start`, a span per step under it, and the model calls with their tokens.
   - **Check the masking:** open a model call's input and output. Your name shows as `[name]`, links as `[link]`, and the user is `u_` followed by letters and digits, never your email.
   - After you approve the resume, the same trace gets `run.resume`.
7. Locally (optional): the same three lines in `ai/.env` trace your local runs too. Leave them empty to trace nothing.

### D. Sentry (you sign up)

1. Go to [sentry.io](https://sentry.io/signup/) → sign up with the **prod** Google account. Choose the free **Developer** plan. If it ever asks for a card, stop: it's the wrong plan.
2. Create two projects: platform **Django**, name `shortlist-web`; platform **FastAPI**, name `shortlist-ai`. Skip the setup wizards: the code is already in.
   - If the plan allows only one project, use one for both; the release and environment still tell them apart.
3. For each project: **Settings** → **Projects** → the project → **Client Keys (DSN)** → copy the DSN.
4. Vercel, in both projects (`shortlist-<x>` with the web DSN, `shortlist-ai-<x>` with the ai DSN):
   - `SENTRY_DSN` = the DSN, all three environments;
   - `SENTRY_ENVIRONMENT` = `production` for **Production**, and `preview` for **Preview** and **Development** (two entries, as in section 12C).
5. Redeploy both.
6. Send one test event from your laptop: put the web DSN in `web/.env` as `SENTRY_DSN`, then in `web/`:
   ```powershell
   uv run python manage.py shell -c "import sentry_sdk; sentry_sdk.capture_message('Shortlist web: Sentry test'); sentry_sdk.flush()"
   ```
   And the ai DSN in `ai/.env`, then in `ai/`:
   ```powershell
   uv run python -c "import sentry_sdk; from shortlist_ai.observability import init_sentry; from shortlist_ai.settings import get_settings; init_sentry(get_settings()); sentry_sdk.capture_message('Shortlist ai: Sentry test'); sentry_sdk.flush()"
   ```
   Expected: each message under **Issues** within a minute, with environment `local`. Open one: there's no user, no cookies and no request body. Then empty `SENTRY_DSN` again in both `.env` files, unless you want local errors in Sentry.
7. In Sentry → **Alerts**, the default "new issue" email alert is enough. A poison Kafka message and an unreachable broker (3 times in a row) arrive as issues.

### E. /status

Signed in with an `ADMIN_EMAILS` account, **Status** is in the top bar (on a wide screen), or go to `/status`. Everyone else gets a 404. What to look at:

- **Today's budgets:** Shortlist's Gemini key against `APP_DAILY_LLM_BUDGET` / `APP_DAILY_EMBED_BUDGET` (amber at 80%, red when used up), and QStash messages against `QSTASH_DAILY_BUDGET`.
- **Runs, last 7 days:** the failure rate, and how long people waited for the first stop (p50 and p95).
- **EarlyBird:** "Polling" in green when the last good poll is under 40 minutes old; the lag after it (it should be 0 or close to it); pending alerts and dead letters.
- **Background tasks** and **Exa errors** by kind (for example "busy" or "out of credits").

### F. Send me

- the Evals run's summary table (a screenshot is fine), or its failing rows;
- whether a Langfuse trace showed anything unmasked (your name, an email, a link);
- whether both Sentry test messages arrived;
- a screenshot of `/status` on prod.

---

## 14. The demo, Docker, security scans and performance (Block 13)

### A. The demo

"Try the demo" on the home page signs a visitor in as a made-up account (Asha Verma, a backend engineer in Pune, with Microsoft's fictional company names) without Google. It's on by default (`DEMO_ENABLED=true`).

1. On the production site, signed out, press **Try the demo**. You land on the jobs list with a blue "Demo" banner.
2. Open Woodgrove Bank: the fit check (88/100), the resume card and the messages are filled in. **Download PDF** opens a sample PDF.
3. Try a change, for example **Add a job**. Expected: "This is the read-only demo, so nothing here can be changed or sent." Nothing is saved and nothing is sent anywhere: every outside call (the AI service, Exa, GitHub, DNS, company sites, Gemini, Storage, QStash, EarlyBird) is refused while a demo page loads.
4. **Leave the demo and use your own resume** signs out.

The account is built on the first visit and rebuilt a week later, so its dates stay believable. To hide the demo, set `DEMO_ENABLED=false` on **`shortlist-<x>`** (web) in Vercel and redeploy. Preview deployments can't use Google sign-in, so check them through the demo.

### B. Docker (nothing to run on your laptop)

There's no Docker on your laptop, and none is needed. On every pull request and every push to `main`, GitHub Actions' **docker** workflow:

1. builds both images (`web/Dockerfile`, `ai/Dockerfile`: `python:3.13-slim`, dependencies from the lockfiles, non-root, with a health check);
2. starts `docker-compose.yml`: web, ai, Postgres with pgvector, and S3Mock standing in for Supabase Storage, in fake LLM mode;
3. runs `.github/scripts/smoke.py`: the demo signed out (jobs, a job, the review screen, stats, a refused write, the sample PDF), then one fake application as a made-up user from upload to a PDF in storage, then each demo page 10 times for the warm server time.

The run's **Summary** page shows the server-time table and the database plans. If it fails, open the **Logs** step: it has every container's output.

The keys in `docker-compose.yml` are throwaways for that test. Never put a real one there.

### C. Security scans

- **CodeQL** (`codeql.yml`) checks Python, JavaScript and the workflows on every pull request and weekly. Findings appear under the repository's **Security** → **Code scanning**. Keep **Settings** → **Code security** → CodeQL "Default setup" **off**: this repository uses its own workflow, and GitHub refuses results from both at once.
- **Dependabot** (`dependabot.yml`) opens update pull requests every Monday morning: both `uv` projects (minor and patch grouped), both Dockerfiles, and the workflow actions. Merge one when its CI is green. For a major version, read its changelog first, or send it to me.
- In **Settings** → **Code security**, turn on **Dependabot alerts** and **Dependabot security updates** (free for public repositories). They're separate from the weekly updates above.
- `pip-audit` already runs in CI for both services.

### D. Cold start (you measure it)

The spec asks for a cold-start check on the deployed site, which I can't reach.

1. Leave the production site unused for at least 30 minutes.
2. In PowerShell, time the first request and then a second one:
   ```powershell
   Measure-Command { Invoke-WebRequest https://shortlist-<x>.vercel.app/healthz -UseBasicParsing } | Select-Object TotalMilliseconds
   Measure-Command { Invoke-WebRequest https://shortlist-<x>.vercel.app/healthz -UseBasicParsing } | Select-Object TotalMilliseconds
   Measure-Command { Invoke-WebRequest https://shortlist-ai-<x>.vercel.app/health -UseBasicParsing } | Select-Object TotalMilliseconds
   ```
3. In Vercel → each project → **Observability** → **Functions**, note the cold starts and the p95 duration for the last day.

### E. Send me

- the three timings and the Observability numbers, for the numbers table in [engineering notes](engineering.md#numbers-measured-with-dates);
- anything the demo shows that looks wrong or made up in a way that could mislead.

---

## 15. Backups and restoring

Supabase's free plan has **no backups**; they start at Pro. You take them yourself.

Supabase's own `supabase db dump` runs `pg_dump` inside Docker (its backup guide starts with "Install Docker Desktop"), so it's not for your laptop. Plain `pg_dump` does the same job without Docker.

### A. Install pg_dump (once)

1. In the **prod** project's **SQL Editor**, run `show server_version;`. Note the first number (for example `17`).
2. Download the PostgreSQL installer for Windows from EDB (<https://www.enterprisedb.com/downloads/postgres-postgresql-downloads>), the same major version or newer.
3. Run it. In **Select Components**, tick only **Command Line Tools**: you need `pg_dump`, `pg_restore` and `psql`, not a server.
   - If the installer won't continue without the server, stop and tell me.
4. The installer doesn't add itself to `PATH`. In PowerShell, keep the folder in a variable each time:
   ```powershell
   $pg = "C:\Program Files\PostgreSQL\17\bin"   # your version's number
   & "$pg\pg_dump.exe" --version
   ```

### B. Take a backup

Do it weekly for prod, and before any migration that drops or rewrites data. The file holds everyone's resumes and applications, so keep it in a private folder **outside the repo** (for example `Documents\shortlist-backups`), never in a public or shared cloud folder.

```powershell
cd $HOME\Documents\shortlist-backups
& "$pg\pg_dump.exe" --dbname "<prod session pooler URL>" --schema=public --no-owner --no-privileges --format=custom --file "shortlist-prod-$(Get-Date -Format yyyy-MM-dd).dump"
& "$pg\pg_restore.exe" --list "shortlist-prod-$(Get-Date -Format yyyy-MM-dd).dump" | Select-Object -First 15
```

- Use the **session pooler** URL (port 5432, your `DATABASE_URL_MIGRATIONS`). The transaction pooler can't run `pg_dump`.
- `--schema=public` takes Shortlist's tables, LangGraph's checkpoint tables and Django's migration history. It leaves out Supabase's own schemas (`auth`, `storage` and the rest), which a new project creates for itself. The `vector` extension lives in `extensions` and is turned on again in a new project (section 1C step 4).
- The second line lists the file's contents: you should see `TABLE` lines such as `public runs` and `public evidence_items`.
- **The PDFs aren't in it.** They live in Storage (the `pdfs` bucket). After a restore into a new project, links to older PDFs stop working.

### C. Restore into a new project

Only when a project is lost for good (deleted, or paused for more than a year; see section 16 C).

1. Create the new project exactly as in section 1C (prod: section 12 B3): Mumbai, Data API **off**, `vector` on in the `extensions` schema, the private `pdfs` bucket and an S3 access key.
2. Restore. Nothing is kept if any statement fails:
   ```powershell
   & "$pg\pg_restore.exe" --dbname "<new project's session pooler URL>" --no-owner --no-privileges --single-transaction --exit-on-error "shortlist-prod-2026-12-14.dump"
   ```
3. In Vercel, on **both** projects' Production values: `DATABASE_URL`, `DATABASE_URL_MIGRATIONS` and the four `STORAGE_S3_*` values of the new project. Redeploy **`shortlist-<x>`** (web) first, then **`shortlist-ai-<x>`**. Both builds are safe to run on a restored database: `migrate` finds nothing to do, and LangGraph's set-up only creates what's missing.
4. Run the hardening query of section 12 D4 on the new project. It must return no rows.
5. Check `/healthz`, sign in, and open a job and its fit report.

**Practise it once** before you need it. The prod Supabase account has one free project slot left: create a throwaway project there (`shortlist-restore-test`), restore a **dev** dump into it with step 2, compare a row count with dev (`select count(*) from evidence_items;` in both SQL Editors), then delete the throwaway project (**Project Settings** → **General** → **Delete project**). Send me the result, or the exact error if step 2 fails.

## 16. When something goes wrong

### A. Rotating each secret

Rotate a secret when it might have leaked (pasted somewhere, a laptop lost, a collaborator leaving), and otherwise about once a year. After a leak, do it at once and remove the old value as soon as the new one works. Vercel only picks up a changed variable on a new deployment: after each change, **Deployments** → the latest **Production** deployment → **⋯** → **Redeploy**.

Generate new random values in `web/` with the same commands as section 12 B4.

| Secret | Where it lives | How to rotate | What users notice |
|---|---|---|---|
| `DJANGO_SECRET_KEY` | web | Generate a new one, replace it, redeploy web. | Everyone is signed out once (Django ties sessions to it). Nothing else changes. |
| `AI_JWT_SECRET` | web and ai (same value) | Generate a new one, put it in both projects, then redeploy ai and web one right after the other. | In the minute between the two deploys, AI requests fail; they work on retry. A page that's streaming a run falls back to polling and keeps going. |
| `FIELD_ENCRYPTION_KEYS` | web and ai (same value) | Generate a new Fernet key and put it **first**, keeping the old one after a comma: `NEW,OLD`, in both projects. Redeploy both. Then in `web/`, with `$env:DATABASE_URL` set to prod's transaction pooler URL (as in section 12 E4), run `uv run python manage.py rotate_encryption`. It prints how many keys and phone numbers it re-encrypted. Then set the variable to `NEW` alone in both projects and redeploy both. | Nothing. Never remove the old key before `rotate_encryption` has run: anything still encrypted with it would be unreadable. |
| `GOOGLE_OAUTH_CLIENT_SECRET` | web | Google Cloud → **Google Auth Platform** → **Clients** → your client → **Add secret**. Both secrets work until you disable one. Put the new one in Vercel, redeploy web, sign in once to check. Then **Disable** the old secret (the earlier one) and, a day later, **Delete** it. A client can have at most two secrets. | Nothing. |
| `GEMINI_API_KEY` | ai; also the GitHub secret for evals (dev key) | AI Studio → **API Keys** → **Create API key** in the **same** Google Cloud project (the free limits belong to the project, so they carry over). Replace it, redeploy ai, run one fit check, then delete the old key in AI Studio. For the evals secret: GitHub → repo **Settings** → **Secrets and variables** → **Actions** → `GEMINI_API_KEY` → **Update**. | Nothing. |
| Database password (inside `DATABASE_URL`, `DATABASE_URL_MIGRATIONS`) | web and ai | Supabase → **Project Settings** → **Database** → **Reset database password** (letters and digits). Put the new password into all four URLs (two per project), redeploy web, then ai. | The site is down from the reset until both deploys finish: pick a quiet moment. |
| `STORAGE_S3_ACCESS_KEY_ID`, `STORAGE_S3_SECRET_ACCESS_KEY` | web and ai | Supabase → **Storage** → **S3** → **Access keys** → **New access key**. Replace both values in both projects, redeploy both, download a PDF to check, then delete the old key in the same list. | Nothing. |
| `GITHUB_TOKEN` | web | GitHub → **Settings** → **Developer settings** → **Fine-grained tokens** → the token → **Regenerate token**. Replace it, redeploy web. | GitHub import fails until the redeploy. |
| `QSTASH_TOKEN` | web; **shared with EarlyBird** | Upstash console → **QStash** → **Settings** → **Reset Token** card → **Reset...**. The dialog shows the next token. Put it in Shortlist's web **and** in EarlyBird, redeploy both, then press **Rotate Tokens**. The old token stops working at that moment. | Nothing, if both apps have the new token before you press **Rotate Tokens**. |
| `QSTASH_CURRENT_SIGNING_KEY`, `QSTASH_NEXT_SIGNING_KEY` | web and ai; **shared with EarlyBird** | Upstash console → **QStash** → **Roll keys**: the current key is replaced by the next one, and a new next key is made. Copy both, put them in web, ai and EarlyBird, redeploy all three. Shortlist accepts either key, so nothing is refused in between. **Never roll twice before updating the apps**: both old keys would be gone and every delivery would be refused. | Nothing. |
| `EARLYBIRD_SHARED_SECRET` (EarlyBird's `SHORTLIST_SHARED_SECRET`) | web and EarlyBird | Generate a new one (section 11 A1), set it on both sides, redeploy both, one right after the other. | Between the two deploys, Telegram notifications fall back to in-app only, and a link code may need to be sent again. |
| `KAFKA_*` credentials | web; owned by EarlyBird's Aiven service | Rotate them in Aiven (EarlyBird's side), update EarlyBird, then Shortlist's `KAFKA_*`, and redeploy web. | EarlyBird jobs arrive late until Shortlist has the new values (section 16 D). |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | ai | Langfuse → the project → **Project Settings** → **API Keys** → **Create new API keys**. Replace both, redeploy ai, check a new trace appears, then delete the old pair in the same list. | Nothing. |
| `SENTRY_DSN` | web and ai (each its own Sentry project) | Sentry → the project → **Settings** → **Client Keys (DSN)**: create a new key, put its DSN in Vercel, redeploy, then disable or remove the old key there. | Nothing. |

Users' own Gemini and Exa keys are theirs: they replace or delete them in **Settings**. They're stored encrypted with `FIELD_ENCRYPTION_KEYS`.

### B. Gemini budget exhaustion

There are two different "out of Gemini" situations, and a third that only looks like one.

**1. Shortlist's own daily budget is used up** (`APP_DAILY_LLM_BUDGET`, default 400 calls, counted per Pacific day):
- Users on a free run see "Today's free runs are used up. Add your free Gemini key (2 minutes) or try again after {time}." The time is midnight Pacific in IST: 13:30 IST in winter, 12:30 IST while the US is on daylight time. Admins are inside the same budget.
- Users with their own Gemini key aren't affected.
- `/status` shows today's count against the budget.
- **What to do:** usually nothing; it resets by itself. If it happens most days, look at AI Studio's rate-limit page for the prod project and raise the budget only up to what Google shows there, leaving room for retries. Never turn on billing to get more.

Embeddings (search) have their own free limit: 100 a minute and 1,000 a day, and Google counts **every resume line and every requirement** as one. A resume is about 40, a fit check up to 20. Running out stops nothing: a run matches lines by their words and says so on its timeline, and a new resume is indexed when its next run starts after the reset. `/status` shows today's count against `APP_DAILY_EMBED_BUDGET` (web only, a warning line for you).

**2. Google refuses before Shortlist's budget is reached** (the project's free limits are lower than the budget, or a burst hits the per-minute limit):
- Shortlist waits out a short retry delay once, then tries the fallback model (`GEMINI_MODEL_FALLBACK`), then fails with "Our AI is busy right now. Please try again in a few minutes." A failed free run gives its trial back.
- A user whose **own** key hits its limit sees "Your free daily limit is used; it resets at {time}." There's no switch to Shortlist's key.
- **What to do:** compare AI Studio's limits for the prod project with `APP_DAILY_LLM_BUDGET`, and lower the budget below Google's daily limit so users get the clear message instead.

**3. Google is overloaded** (503 "This model is currently experiencing high demand" in the ai logs; not a quota, and not fixed by a key from another account: every free-tier key gets the same answer):
- Each call tries the main model, the fallback, then the spares (`GEMINI_MODELS_SPARE`), pausing after each round, for up to 45 s (`LLM_RETRY_BUDGET_S`). Users then see "Google's Gemini is overloaded right now … It isn't a quota problem."
- **What to do:** usually nothing; it passes. If it lasts, check AI Studio's rate-limit page for other text models with free limits and add those that take thinking level `minimal` to `GEMINI_MODELS_SPARE` in the ai project (a JSON list), then redeploy ai.

### C. A Supabase pause

A free project pauses after a week without activity. Prod shouldn't pause: the 03:45 IST maintenance schedule touches the database every day. The dev project pausing while you're away is normal.

**How it shows:** `https://shortlist-<x>.vercel.app/healthz` returns 503 with `"database": "unreachable"`; pages show an error; QStash deliveries fail and are retried.

**What to do:**
1. Supabase dashboard → your organization → the paused project → **Resume project** → confirm. A paused project can be resumed for up to a year after it was paused, with its data and settings.
2. When it's back, open **Connect** and check the two pooler URLs still match `DATABASE_URL` and `DATABASE_URL_MIGRATIONS`. If they changed, update both projects and redeploy.
3. Check `/healthz` → `"database": "ok"`.
4. Nothing to replay by hand:
   - follow-ups that were due catch up on the next 10:15 IST run, one step per application per day;
   - EarlyBird's events weren't committed while the database was down, so the next tick reads them;
   - failed background tasks show on `/status`.
5. If prod paused, find out why: Upstash console → **QStash** → **Schedules** → is `shortlist-maintenance` there and succeeding? If not, run `setup_schedules` again (section 11 C4).

After more than a year, a project can't be resumed from the dashboard: restore your latest dump into a new project (section 15 C).

### D. Kafka down

**How it shows:** after 3 failed consumer ticks in a row (about 30 minutes), each admin gets one notification: "EarlyBird's Kafka didn't answer 3 times in a row…". `/status` shows the last good poll, failures in a row and the last error.

**What's affected:** only EarlyBird's jobs and alerts, which arrive late. Everything else in Shortlist works. An alert whose posting hasn't arrived yet waits up to 24 hours.

**What to do:**
1. Read the last error on `/status` (Vercel logs show it too: `earlybird kafka unreachable reason=…`).
2. Aiven console (EarlyBird's account) → the Kafka service: is it running? EarlyBird depends on it too, so check EarlyBird as well.
3. If Aiven is fine, compare Shortlist's `KAFKA_*` values with EarlyBird's current ones: rotated or expired certificates and passwords are the usual cause.
4. When it works again, the next tick (within 15 minutes) continues from the last committed offset and clears the failure count. Nothing to replay by hand, as long as the messages are still inside the topics' retention (EarlyBird's Kafka settings).

**To switch EarlyBird off for a while:** set `EARLYBIRD_ENABLED=false` in web, redeploy, and delete the `shortlist-consume-earlybird` schedule in the Upstash console. That saves 96 QStash messages a day. To switch back: set it to `true`, redeploy, run `setup_schedules`.

### E. QStash budget warnings

**How it shows:** once a day (UTC day), each admin gets "Background messages today: N, over the daily budget of 250. QStash's free plan (shared with EarlyBird) stops at 1,000." `/status` shows today's count.

The count is every delivery Shortlist receives, retries included, plus each auto-prepare run sent to the AI service. A quiet day is about 100: 96 consumer ticks (with EarlyBird on) and the two daily schedules, plus one message per background task.

**What to do:**
1. Upstash console → **QStash** → **Logs**: what's being delivered most? Look for the same URL failing and being retried.
2. A failing endpoint: fix the cause (`/status` lists failed tasks), and the retries stop.
3. Many auto-prepare runs: each user is capped at 3 a day, so this only matters with many users.
4. QStash's free plan allows 1,000 messages a day for **both** apps together; past that, publishing fails for the rest of the day. Background tasks Shortlist can't publish show as failed on `/status`. If you're close: switch the EarlyBird consumer off (section 16 D) for the rest of the day, and tell EarlyBird's side.
5. `QSTASH_DAILY_BUDGET` only sets when you're warned. Raising it doesn't raise QStash's limit.

### F. Deleting a user by hand

Users delete their own account in **Settings** → **Delete everything…** (or `/privacy/delete`). Do it by hand only when someone can't sign in any more and asks by email. Act only on a request sent **from the account's own email address**.

In `web/`, PowerShell. Use the prod values for the database **and** Storage: with dev Storage values, the PDFs would be looked for in the wrong bucket and left behind.

```powershell
$env:DATABASE_URL = "<prod transaction pooler URL>"
$env:STORAGE_S3_ENDPOINT = "<prod endpoint>"
$env:STORAGE_S3_REGION = "<prod region>"
$env:STORAGE_S3_ACCESS_KEY_ID = "<prod access key id>"
$env:STORAGE_S3_SECRET_ACCESS_KEY = "<prod secret>"
uv run python manage.py shell -c "from shortlist.accounts.models import User; from shortlist.privacy.services import delete_everything; delete_everything(User.objects.get(email='person@example.com')); print('Deleted')"
Remove-Item Env:DATABASE_URL, Env:STORAGE_S3_ENDPOINT, Env:STORAGE_S3_REGION, Env:STORAGE_S3_ACCESS_KEY_ID, Env:STORAGE_S3_SECRET_ACCESS_KEY
```

- It's the same code as the button. It deletes the PDFs from Storage first, then in one transaction their runs' checkpoints, their AI usage rows, and the account with everything that belongs to it (profile, evidence, jobs, runs, resumes, people, emails, applications, notifications, keys, the EarlyBird link).
- `User.DoesNotExist`: check the address. `DeleteFailed`: Storage refused, and **nothing** was deleted; check the four Storage values and run it again.
- Langfuse traces and Sentry events hold no names or contact details (user ids are hashed), so there's nothing to delete there. EarlyBird keeps its own data: point them to EarlyBird's own deletion.
- Reply to the person that it's done.

## 17. People search with Shortlist's Exa key

Hunter, PDL and Tomba all refuse personal and college email addresses at sign-up, so students can't get their own keys (Shortlist dropped PDL and Hunter on 2026-12-08). Exa accepts a personal Gmail and gives **$10 of credit a month, with no card**. Shortlist uses one Exa key for everyone:

- Each user gets **5 free people searches a day** (admins: no limit). Each search runs up to 5 Exa searches at once: alumni of their college, the same role, founders and engineering managers, recruiters in the job's city, and anyone who works there in that city. It costs about $0.035. Exa charges per search (up to 10 results each), not per person. The card shows the **best 20, 10 a page**, with the headings taking turns so each page mixes alumni, the same role, recruiters and leaders. Everyone else found is kept in reserve: when someone is marked as having left, the next one moves up for free. **Find more people** shows only while fewer than 20 are on the card; it looks twice as far down the results (about $0.09).
- Everyone together stops at `EXA_MONTHLY_BUDGET_USD` (default $9) in a calendar month (UTC). Then the card says the free searches are used up until the 1st.
- Someone is shown only if their profile says they work at the company **now**. Every reason tag ("From BIT Mesra", "Same role", "Recruiter · Bengaluru", "Also worked at …") comes from their profile.
- Exa gets the company, the role, the job's city and the user's college's name. Nothing else about the user.
- After those, the same searches run on the user's own free Exa key if they added one (**Settings** → **Your keys** → **Exa**).

### A. Make the key (you do this; I can't create accounts)

1. Sign in at **dashboard.exa.ai** with the account you made. Never add a card. If Exa asks you to choose a plan, stay on the free one.
2. Open **API Keys** and create a key named `shortlist-prod`. Copy it with its copy button. Paste it only into Vercel (step B). Never paste it into a chat.

### B. Put it in Vercel

1. Vercel → the **web** project → **Settings** → **Environment Variables** → **Add New**.
2. Key `EXA_API_KEY`, value: paste the key. Environments: **Production** (and Preview if you test there). Mark it **Sensitive**. **Save**.
3. **Deployments** → the latest → **⋯** → **Redeploy** → **Redeploy**. If Vercel asks you to verify your identity, enter the code it emails you.

### C. Check it

1. Open a job. The "People who could refer you" card says **"Free: 5 of 5 searches left today."** (admins: "Free.").
2. Click **Find people at …**. Within about 15 seconds, up to 20 people appear, 10 a page, under headings (From your college, Same role, Recruiters and HR, Founders, leaders and managers, Others), each with **Open LinkedIn** or **Open profile**.
3. Vercel → web → **Logs**, search `exa people`. Each search logs one line like `exa people results=10 person=10 work=10 school=9 highlights=0 hosts=linkedin.com dates=9999-99-99,None cost=0.0070`. It shows counts, link hosts and the shape of dates only, never anyone's name.
4. Exa's dashboard → **Usage** shows the spend. It should match about $0.035 a search.

### D. When it goes wrong

- **"People search isn't working right now"**: Exa refused the key (`exa search failed status=401` in the logs). Make a new key (A2) and replace `EXA_API_KEY` (B), then redeploy.
- **"People search is busy"** or **"didn't answer"**: Exa was slow or overloaded. Try again in a minute; `/status` counts the failures under Exa.
- **"used up for this month"**: the budget is spent. It comes back on the 1st. Exa's dashboard shows the real balance. Don't raise `EXA_MONTHLY_BUDGET_USD` above 10 unless the account has more free credit; never add a card.
- **Nobody found**: few public profiles name the company. The free LinkedIn links on the card still work.

---

## 18. Daily reminders with Vercel Cron (no QStash)

The live site doesn't use QStash, so the tracker's daily run (the day-5 "Any reply?", the day-7 and day-14 follow-ups, the day-21 close) and the nightly clean-up never ran. Vercel Cron runs them once a day instead. It only needs a password that Vercel sends with each call, so nobody else can start them.

### A. Add the secret (you do this; I never see it)

1. Open <https://vercel.com> → the **web** project (the one at `tryshortlist.vercel.app`) → **Settings** → **Environment Variables**.
2. Click **Add Environment Variable** (or **Add New**).
   - **Key:** `CRON_SECRET`
   - **Value:** type a long random string: at least 32 letters and digits, mixed, no spaces. You never need to type it again, so it doesn't have to be memorable.
   - **Environments:** tick **Production** only.
3. Click **Save**.
4. Go to **Deployments** → the top one marked **Production** → **⋯** → **Redeploy** → **Redeploy**. The new value only reaches the site after a deploy.

### B. Check it

1. Tell me when the redeploy is done. I'll call the endpoint without the secret: it should answer 401 (before step A it answers 503, "CRON_SECRET isn't set").
2. In the project, open **Observability** → **Schedules** → the **Cron Jobs** tab. Three jobs are listed: `/internal/cron/maintenance` (22:00 UTC), `/internal/cron/daily_followups` (04:00 UTC) and `/internal/cron/daily_reminders` (05:00 UTC, from section 19). On the free plan each runs at some minute within its hour: 03:30–04:29, 09:30–10:29 and 10:30–11:29 IST.
3. The day after, click **View Logs** next to each: a call with status 200. A 401 means the value in Vercel changed after the last deploy: redeploy.

### C. Turning it off

The same **Cron Jobs** tab has **Disable Cron Jobs**. It stays off until you enable it again there. If you ever set up QStash's schedules (section 9 B), turn these off: one daily run is enough.

---

## 19. Reminder notifications and emails

Settings → **Reminders** lets each user get a notification on their devices and an email when something new is waiting on them, around 11 AM IST. Both are free. Notifications need one key in Vercel; emails need a Gmail account made for Shortlist. Until each is set, its row says "Not set up on this site yet".

### A. The notification key (one paste)

1. I put a new private key on your clipboard (it's never shown).
2. In Vercel → the **shortlist** project → **Settings** → **Environment Variables** → **Add Environment Variable**: Key `VAPID_PRIVATE_KEY`, Type **Secret**, Environment **Production** only. Paste the value, **Save**.
3. Don't change it later: every browser that turned notifications on would need to turn them on again.

### B. A Gmail account for Shortlist (you do this; I can't make accounts)

1. Make a new Google account (for example `shortlist.reminders@gmail.com`). Using a separate one keeps your own Gmail out of it.
2. Turn on **2-Step Verification** for it (Google Account → **Security**). App passwords only exist with it on.
3. Open <https://myaccount.google.com/apppasswords>, type the name `Shortlist`, click **Create**. Google shows a 16-letter password once: copy it.
4. In Vercel, add two variables (Production only):
   - `REMINDER_EMAIL_ADDRESS` = the new Gmail address (Type **Config** is fine).
   - `REMINDER_EMAIL_APP_PASSWORD` = the 16-letter password (Type **Secret**; spaces don't matter).
5. Changing that Google account's password cancels the app password: make a new one and replace the value.

### C. Redeploy and check

1. **Deployments** → the top **Production** one → **⋯** → **Redeploy** (Vercel may email a code to confirm it's you).
2. Sign in to Shortlist → **Settings** → **Reminders**:
   - **Email** → **Send a test**: it arrives from "Shortlist" within a minute. The first one may land in Spam: mark it **Not spam**.
   - **Notifications on this device** → **Turn on**, allow, then **Send a test**. On an iPhone, first add Shortlist to the Home Screen (Share → **Add to Home Screen**) and open it from there.
3. Gmail lets a personal account send about 500 emails a day; the daily pass stops at `REMINDER_EMAILS_PER_DAY` (400). If Gmail refuses the app password, Vercel's logs say "Gmail refused the app password".

## 20. Staying inside the free tiers

Checked on 2026-12-09 (Vercel Usage, Supabase Usage, AI Studio Usage and Rate Limit). What runs out first, and what to look at:

| Service | Free limit | Where to look | Notes |
|---|---|---|---|
| Vercel (whole team, last 30 days) | 1M function calls, 4 h active CPU, 360 GB-h memory, 1M CDN requests, 100 GB transfer, 10 GB storage | Vercel → **Usage** | Going over **pauses every deployment** until support lifts it. Storage is the one that ran close (8.6 GB on Dec 9, with Fledgling's projects): keep **Deployment Retention** at 1 day on both Shortlist projects. |
| Supabase (whole org, per cycle) | 500 MB database per project, 5 GB egress, 1 GB storage | Supabase → Organization → **Usage** | EarlyBird shares the org and uses most of the egress. |
| Gemini, Shortlist's key (`shortlist-prod`, per project, resets at midnight Pacific) | 3.5 Flash-Lite and 3.1 Flash-Lite: 15/min, 500/day each; 3.6 Flash and 3 Flash: 5/min, 20/day; Gemma 4 31B: 30/min, 16K tokens/min, 14,400/day; Embedding 2: 100/min, 1,000/day | AI Studio → **Rate Limit** (project `shortlist-prod`) | |
| Exa, Shortlist's key | $10 a month, back on the 1st | dashboard.exa.ai → **Usage** | `EXA_MONTHLY_BUDGET_USD` (9) stops it first, shared out by day: each day may spend twice its share of what's left of the month, so it lasts to the 1st (users then see "used up for today"). |
| Gmail (shortlist.reminders) | about 500 emails a day | | `REMINDER_EMAILS_PER_DAY` (400) stops it first; test emails are 5 per user a day. The daily pass signs in once. |

Not used in production (so they can't run out): QStash, Sentry, Kafka, a GitHub token.

Without QStash, tasks run inside the request that starts them, so the daily follow-up and reminder passes don't hand what's left to a fresh task (it would share the same 300 s function): what they didn't reach waits for the next day's pass.


## 21. Before a launch or a busy post

The `uptime` workflow (`.github/workflows/uptime.yml`) checks the live site: `/healthz` (web and its database), the home page, and the AI service's `/health?warm=1`, which also loads the model code. On its own it runs every 3 hours. If three checks in a row fail, the run fails and GitHub emails you.

Vercel keeps an idle instance loaded for 5 to 7 minutes (measured 2026-12-11). After that, the next visitor waits about 2 seconds for a cold start instead of 0.1 s. Keeping the site warm around the clock would mostly pay cold starts, because GitHub's schedules are often late, and would use up Hobby's 4 hours of CPU a month. So warm it up only for a busy moment:

**About 10 minutes before posting a link somewhere busy (LinkedIn, a group, a talk):**

1. GitHub → **Actions** → **uptime** → **Run workflow** → hours **3** → **Run workflow**. It checks every minute for that long, so both services stay loaded while people arrive. Running it again replaces the run already going.
2. Open the run: each line is `time service status seconds`. Warm answers take well under a second.
3. Open the home page once yourself and press **Try the demo**: that's what most visitors will do first.

**What runs out first when lots of people try it on the same day:**

- **Shortlist's Gemini key:** at most 2 runs at once (`APP_MAX_CONCURRENT_RUNS`). The third person to start a run sees "Busy, try again in a minute". The daily budget is 400 calls (`APP_DAILY_LLM_BUDGET`), about 40 runs. After that, new users are walked through making their own free key, and their runs aren't capped. The demo needs no AI, so it keeps working whatever happens.
- **Exa people search:** today's share of the month's $9. After that, users see "used up for today" and still get the LinkedIn search links.
- **Vercel:** see section 20. Check **Usage** the day after a busy post. A check on a warm instance costs about 50 ms of CPU, so 5 hours of launch mode is under a minute of the 4 hours a month; the 3-hourly check, which usually meets a cold start, is about 10 minutes a month.

GitHub turns off scheduled workflows in a repository with no activity for 60 days. If that happens, **Actions** → **uptime** shows a button to turn it back on.
