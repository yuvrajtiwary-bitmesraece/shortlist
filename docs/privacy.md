# Privacy: what Shortlist keeps, and why

The in-app version is at `/privacy` (public). This file is the maintainers' version: the same data map, plus where each rule lives in the code. Keep both in step when anything here changes.

## Principles

- **Shortlist prepares; the user sends.** Nothing is sent on the user's behalf. No LinkedIn scraping or automation. No auto-apply.
- **Nothing invented.** Every claim on a resume or in a message traces to the user's own evidence.
- **Contact details stay out of the AI.** The resume text is masked before extraction: name → `[NAME]`, emails, phone numbers and URLs → placeholders (`web/shortlist/profiles/contact.py`). The phone number is stored encrypted and only decrypted to print it on the PDF.
- **Keys are locked away.** API keys are encrypted with Fernet (`FIELD_ENCRYPTION_KEYS`), never logged, never sent to the browser (last 4 characters only) and never put in a prompt. The AI service decrypts a Gemini key only to build the client for one request (`ai/shortlist_ai/quota.py`).

## Where data is stored

| Place | What | Region |
|---|---|---|
| Supabase Postgres | Every row below | `ap-south-1` (Mumbai) |
| Supabase Storage (private bucket `pdfs`) | Approved resume PDFs, under `<user id>/<version id>/` | `ap-south-1` |
| Vercel functions | Nothing at rest; they process requests | `bom1` (Mumbai) |
| Upstash QStash | Task ids only (the arguments stay in `task_results`) | Upstash's region |
| Langfuse Cloud (only with `LANGFUSE_*` keys set) | Masked traces of runs | The region chosen at sign-up (EU by default) |
| Sentry (only with `SENTRY_DSN` set) | Errors and 10% of request timings, scrubbed | Sentry's region (US by default) |

The Supabase `anon` and `authenticated` roles have no access to any table (each migration revokes it); only the server's own connection reads them.

## The data map

| What | Why | Sent to | How long |
|---|---|---|---|
| Google account email and name | Sign-in | Google (OAuth) | Until delete everything |
| Sign-in session (`django_session`) | Staying signed in | Nobody | 30 days; expired ones are deleted nightly |
| Uploaded resume PDF | Extracting the profile | Nobody; never stored. Kept: SHA-256, page count, the masked extraction until confirmed | While it's read |
| Profile, entries, evidence, skills, links | Fit check, tailored resume, messages | Gemini (masked) | Until the user deletes them or everything |
| GitHub username and imported public work (merged PRs, owned repos; `web/shortlist/profiles/github.py`) | More evidence | GitHub (the username: on Shortlist's read-only `GITHUB_TOKEN` when one is set, else through GitHub's REST API without a token); Gemini like other evidence, with emails and phones masked (`mask_private`) | Until the user deletes them or everything |
| Phone number | Resume PDF header | Nobody (encrypted) | Until deleted |
| Jobs the user adds, fit reports, resume versions, drafts | Preparing applications | Gemini (job post and evidence) | Until delete everything |
| Resume PDFs | Download (60-second presigned links) and share links | Whoever holds a share link, until it's turned off | Until delete everything |
| Run events | Timeline after reload | Nobody | 30 days |
| LangGraph checkpoints | Resuming and retrying runs | Nobody | 7 days after a run finishes |
| Referrer candidates | Public LinkedIn links of people who could refer | Exa (Shortlist's key, or the user's own once today's free searches are used): the company, role, job's city and the user's college name | 30 days if left `shown`/`left` |
| Work emails (`email_contacts`) | Cold emails | Nobody gets user data: Shortlist reads the company's public pages (as its robots.txt allows), asks Exa (Shortlist's key, or the user's own once today's free lookups are used) for public pages naming the company, and asks Google's public DNS for its MX record. Only the company's name and domain are sent; for "Search the web for their email", also that one person's name | 30 days unless the user applied to that job |
| What public sources say about a company's email (`company_mail`: domain, MX and who runs it, addresses seen and where; no user) | Sharing a lookup between users for 7 days | Nobody | 30 days |
| Forms of address that went through or bounced at a domain (`mail_forms`: domain, form such as "firstname.lastname", counts; no address, name or user) | Telling every user how a company's addresses look once someone's email went through | Nobody | A year after the last change |
| Messages opened in Gmail | The user sends them | Gmail, only when the user clicks **Open in Gmail**: the browser opens a compose link carrying the draft (≤ 2,000 characters). Shortlist sends nothing | Only the draft, as above |
| Applications, events, notifications | Tracker and reminders | Gemini writes follow-ups from the job alone; names are filled in afterwards | Until delete everything; read notifications 60 days |
| Reminder choice and what the last reminder covered (`reminders`: email on/off, when, the keys of the waiting items) | Remind only when something new is waiting | Nobody | Until delete everything |
| Browsers with notifications on (`push_subscriptions`: the push service address and keys the browser gave, a label like "Chrome on Android") | Reminder notifications (`web/shortlist/tracker/webpush.py`) | That browser's push service (Google, Mozilla, Apple or Microsoft): each message is encrypted for the browser alone, so the service sees only that a message went to that address | Until turned off, the browser drops it, or delete everything |
| Reminder emails | Reminders for users who leave email on | Google (Gmail's mail server, as the Shortlist Gmail account sends it): the user's email address, first name, and the titles of the waiting items (company and job title) | Not kept by Shortlist; Google keeps the sent mail in that account |
| EarlyBird link (`earlybird_links`: EarlyBird user id, linked at) | Alerts into the inbox; notifications through EarlyBird's Telegram bot | EarlyBird: each notification's text, a button link, the EarlyBird user id | Until the user disconnects or deletes everything |
| Link codes (`link_codes`) | Linking through the bot | EarlyBird (the code, through the user's own Telegram message) | 10 minutes; rows go a day later |
| EarlyBird jobs (shared, no owner) | Parsed once for everyone they were sent to | Gemini (the post, during someone's run) | 14 days unless in some user's inbox |
| `processed_events`, `pending_alerts`, `dead_letters` | Applying each Kafka event once; alerts waiting for their job; unreadable events | Nobody | 7 days / 24 hours / 30 days |
| Auto-prepare rows (`earlybird_auto_prepares`) | At most 3 background runs a day; telling the user once | Nobody | With the run |
| API keys (Gemini, Exa) | Calling those services | Only the key's own service | Until the key or everything is deleted |
| `security_events` (key added/removed, export, delete everything) | An audit trail of sensitive actions (included in the export) | Nobody | Until delete everything |
| `llm_usage_daily` | The app's daily budget; own-key usage counted under the user id | Nobody | 90 days |
| Rate-limit counters | Abuse limits | Nobody | 2 days |
| `task_results`, `qstash_usage_daily` | Background work | QStash (ids only) | 30 / 90 days |
| `provider_errors_daily` (counts by provider and kind; no user) | `/status` | Nobody | 90 days |
| Run traces (only with Langfuse keys) | Finding why a run went wrong | Langfuse: prompts and replies with names, emails, phone numbers and links masked; a salted hash instead of the user id | 30 days (Langfuse Hobby's data access) |
| Error reports (only with a Sentry DSN) | Fixing errors | Sentry: the error, the route and timings; no user, cookies, headers, bodies, query strings or local variables | 30 days (Sentry Developer's lookback) |

The nightly clean-up (`web/shortlist/tasks/maintenance.py`) enforces the retention column.

## Gemini

- The free tier is free of charge, and Google's terms say free-tier content may be used to improve its products. That is why contact details are masked first. The in-app page says this plainly.
- Shortlist's own key covers each user's 2 free runs, inside a daily budget (`APP_DAILY_LLM_BUDGET`, `APP_DAILY_EMBED_BUDGET`). After that, the user's own free key (their own Google Cloud project, so their own limits) runs everything, reading their resume and embedding their evidence included. Shortlist's key reads the resume only for users without a working key of their own.
- Billing is never turned on, and users are told not to turn it on.
- No search grounding.

## Exa and work emails

People search runs only when the user asks (Find people). Shortlist's own Exa key searches public profiles (the company, role, city and college name only). The results are used only to show public profile links, and are kept minimally and briefly (30 days unless acted on). Once the user's free searches for the day (or Shortlist's budget for the month) are used, the same searches run on the user's own Exa key if they added one; the same data goes to Exa either way.

Work emails come only from public sources, when the user clicks: addresses the company publishes on its site (only the pages its robots.txt allows), and pages that mention its domain. Never GitHub: its Acceptable Use Policies forbid using its information for unsolicited email; LinkedIn's pages are left out too. A person's likely address is worked out on Shortlist's side from the company's pattern, and labelled as such; so is a guess, which the user tests by sending one email. When the user says an email bounced or went through, Shortlist keeps that on the address and adds one to a count for that form of address at that domain (no address, name or user in the count). No outside service checks addresses: the free verifiers either forbid checking guessed addresses or need a purchase or an account review first, and Gravatar's API terms forbid helping send unsolicited email. A person's name leaves Shortlist only when the user presses "Search the web for their email" under them: then their name and the company's domain go to Exa as a search query. Names found next to addresses on public pages are kept with the company's cached addresses (30 days), to tell whose address is whose. Emails found are kept 30 days unless the user applied. People Data Labs and Hunter were used until 2026-12-08, each on the user's own key; the keys saved for them were deleted when they were removed, and so were PDL's monthly credit counts.

## EarlyBird

Off unless `EARLYBIRD_ENABLED`. Shortlist reads EarlyBird's job and alert events from Kafka (consumer group `shortlist`); an alert only lands in an inbox when that EarlyBird user linked a Shortlist account themselves, with a one-time code. Notifications sent through EarlyBird carry only the notification's text and a link back into Shortlist, signed with the shared secret. A 404 from EarlyBird (the user blocked the bot) removes the link. Auto-prepare runs only on the user's own Gemini key, never on a free run.

## The demo

"Try the demo" (`POST /demo`, on unless `DEMO_ENABLED=false`) signs a visitor in as one shared, made-up account, `demo@shortlist.invalid`: Asha Verma, with Microsoft's fictional company names and `example.com` links. Nothing in it belongs to a real person. For that account, `DemoMiddleware` refuses every write, runs every page in a transaction that's rolled back, and blocks every outside call (the AI service, Gemini, Exa, GitHub, DNS, company sites, Storage, QStash, EarlyBird) before anything is sent. A visitor leaves only the session cookie and its `django_session` row, deleted the night after it expires. The account is rebuilt a week after it was built.

## Export

`POST /privacy/export` (signed in) returns one JSON file (`web/shortlist/privacy/services.py`): account, profile (phone decrypted), entries, evidence (no embeddings), jobs, runs with fit reports, resume versions (no share tokens), drafts, referrers, work emails, applications with their events, notifications, key details (provider, last 4, status), security events, and the EarlyBird link (EarlyBird user id, linked at). Each export is recorded as a `security_events` row of type `export`.

## Delete everything

`/privacy/delete`, confirmed by typing "delete":

1. The user's PDFs are deleted from Storage (header-signed SigV4 DELETE). If Storage refuses, **nothing** is deleted and the user is told to try again.
2. In one transaction: the LangGraph checkpoints of the user's runs, `llm_usage_daily` rows under their user id, and the user. Every table with a user foreign key cascades (pasted jobs included); shared EarlyBird jobs stay, as they aren't the user's. One exception: `referrer_searches` is also the ledger of what Shortlist's Exa key spent this month, so its rows stay with only the company domain, cost and time (no user, job or steps), and maintenance deletes them after two months. Otherwise an account deleted and made again would take its spend off the month's budget.
3. The user is signed out.

The log keeps only "deleted everything user_id=…". The `delete_all` security event is deleted with the user.

## Tracing, errors and logs

- **Langfuse** (`ai/shortlist_ai/tracing.py`): one trace per run. The SDK's mask runs before anything is exported: emails, phone numbers and links become `[email]`, `[phone]`, `[link]`; the name of every user with a run in progress becomes `[name]`; `user_id` values become `u_` + an HMAC (keyed from `AI_JWT_SECRET`); values under keys like `share_token`, `phone`, `email`, `api_key`, `secret` are dropped. Contact details never reach Gemini anyway (see Principles); the mask is the second line. Without both `LANGFUSE_*` keys the SDK isn't even imported.
- **Sentry** (`web/shortlist/ops/observability.py`, `ai/shortlist_ai/observability.py`): sentry-sdk 3 replaced `send_default_pii` with `data_collection`; every category that could hold personal data is off. Only the Django and FastAPI integrations run, so outgoing calls (which carry provider keys) aren't recorded. `before_send` drops the user, request body, cookies, headers and query string, and masks emails, phone numbers and share-link tokens in messages.
- **Logs**: JSON lines with a request id; the code logs ids, routes and counts, never names, emails, resume text or keys. Vercel keeps runtime logs for its plan's period.
- **Delete everything** doesn't reach Langfuse or Sentry: they hold no names, emails or raw user ids, and they expire after 30 days.
