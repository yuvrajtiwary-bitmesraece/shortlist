# How it works, step by step

The README has the short version. This is each part in detail: what runs where, what's checked, and what's stored. The decisions behind them are in [`adr/`](adr/README.md); where the build differs from the spec, [`spec-deltas.md`](spec-deltas.md) says why.

## How a resume becomes evidence

The PDF is read in the web service, and the name, emails, phones and links become `[NAME]`, `[EMAIL]`, `[PHONE]`, `[URL_n]`. Only that masked text goes to the AI service, which extracts structured data with Gemini and flags any bullet that isn't word for word. The user confirms on an editable screen, and each bullet, skills line, achievement and education entry becomes an evidence item. Each item has a generated `tsvector` and a 768-dimension embedding. Search combines the vector top 20 and the full-text top 20 with reciprocal rank fusion.

## How a job becomes a fit report

A job is pasted, or read from its link. Greenhouse, Lever and Ashby links go through their public JSON APIs. ADP Workforce Now career pages are drawn by JavaScript, so a link to one is read through the public job data its page loads (`job-requisitions/{jobId}?cid=…`, no sign-in). Other pages are fetched by an SSRF-safe client: HTTPS only, every address checked as public and pinned at connect, at most 2 redirects (each re-checked), 8 s and 2 MB caps. LinkedIn and Naukri links are never fetched; the user pastes the text. When a link can't be read, the form says why (it answers 422, which HTMX is set to draw), and any other failed request (a server error, a timeout, no connection) shows a short message at the bottom of the page (`static/js/app.js`). The AI service parses the job once (cached on the job) and works out this user's deal-breakers from their profile. A run is a LangGraph graph: `load_context → parse_job (if needed) → retrieve_evidence → fit_check → knockout_gate`.
- `retrieve_evidence` runs one hybrid search per requirement, from a single embedding batch.
- `fit_check` asks Gemini to mark each requirement proven, partial or missing, citing evidence by short id (`e1`, `e2`, …). Ids it didn't get are dropped, and a "proven" with nothing cited becomes "missing". The score is computed in code, not by the model.
- `knockout_gate` pauses with LangGraph's `interrupt()` when a deal-breaker blocks, and resumes in a new request from the Postgres checkpoint.

The browser streams each step from the AI service over SSE (`fetch` with a 10-minute token). If streaming fails, it falls back to HTMX polling of `run_events`. One active run per user is enforced by a partial unique index.

## How a fit report becomes a one-page resume

After the gate, the agent goes on: `draft_resume → verify_claims → critic`, redrafting at most twice, then `human_review → render_pdf → finalize`.
- `draft_resume` ranks the user's own lines by how well they fit the job, and may reword a line. Every entry and every line is kept in the resume's own order; the ranking only decides what goes first if the page runs out. The model never writes org names, titles or dates. Limits (8 lines a job, 6 a project or other entry, 8 projects, 40 lines in all) only stop runaway drafts.
- `verify_claims` checks every number and tech term in a line against the evidence it cites (code), then asks Gemini, in one batched call, whether the evidence supports each reworded line. A line still unsupported after two redrafts goes back to the user's original.
- `human_review` pauses for the user: it says how many lines were reworded, and each line shows the removed words (struck through on red) and added words (underlined on green) and its evidence, with keep / original / edit / remove. An edit that names something the evidence lacks needs a second "keep anyway".
- `render_pdf` compiles the resume with Typst on A4 in XCharter (the free Bitstream Charter, bundled in `ai/shortlist_ai/pdf/fonts` with its licence), laid out like a classic LaTeX resume: name and two contact lines, blue section rules, bold org with dates on the right, an italic role and place line, and links as words ("GitHub", "Live", a PR's "#123") rather than raw URLs. If it runs past one page it first tightens the type and spacing (up to 4 steps), and only then drops the lowest-ranked lines, never an entry's only line (at most 16). It uploads the PDF to a private bucket. Downloads and the `/r/<token>` share link redirect to a link that works for 60 seconds.

## How an approved resume becomes messages

`draft_outreach` fills the user's templates in code (Settings → templates; only the ones they changed are stored). In the job's own messages `{first_name}` is "there"; each person found later gets their own copy with their first name.
- The LinkedIn note is shortened to 200 characters (300 with Premium) in a fixed order: location, brief, role, then the resume link. The page says what was left out.
- The cold email's one "why me" line is the only model-written part. It may cite only proven must-haves, and goes in only if it passes the same number and tool checks as resume lines.
- **Open in Gmail** is a compose link kept under 2,000 characters; nothing is ever sent for the user.
- Application answers: the user pastes up to 5 questions; each gets its own hybrid search, and one model call drafts answers of at most 80 words. An answer that cites nothing or fails the checks is flagged for the user to answer themselves.

## How a job finds people who could refer you

Shortlist's own Exa key searches public profiles: 5 searches a day per user, within a monthly Exa budget for everyone (`EXA_MONTHLY_BUDGET_USD`), then the user's own free Exa key. One search runs up to 5 Exa queries at once (alumni of the user's college, the same role, founders and managers, recruiters in the job's city, anyone there in that city) and keeps only people whose profile says they work at the company now.
- Results are ranked in code, each with reason tags taken from the profile, and only the fields the card shows are stored. The card shows the best 20; the rest wait in reserve for when someone is marked as having left.
- Each person gets a connection note and referral request with their first name, written by the AI service from the user's templates; the user opens LinkedIn and sends them themselves.
- When no search can run (the free searches are used and the user has no Exa key of their own) and nobody was found yet, the card shows labelled sample people. People already found stay either way. Free LinkedIn search links (people from the user's college, the role, recruiters) are always there.
- People Data Labs (each user's own key) was used until 2026-12-08. It refuses personal and college email addresses at sign-up, so students couldn't get a key; it was removed, with the keys saved for it.

## When the free share runs out: the user's own key

Shortlist's keys pay first (`web/shortlist/keys/own.py`). Once the user's free share for today is used, or Shortlist's budget for the month, a user who saved their own free key carries on with it, with no Shortlist limits: only their provider's.
- **Exa** (people searches, email lookups, "Search the web for their email"): the card says the free ones are used and offers **Add your free Exa key (2 minutes)**. The key page tests a key with one small `lite` search (about $0.004 of the user's own credit). Searches on it are recorded as `exa_own`, so they don't count against Shortlist's budget, and the card says "This search used your own Exa key."
- **Gemini:** a saved key runs everything: runs, reading new jobs, drafting answers, reading resumes, and embedding and searching evidence. The web side's daily caps on reading new jobs, reading resumes and drafting answers are lifted with it. A new user without a key reads their first resume on Shortlist's key (10 a day). If Google refuses the user's key, or it hits its own daily limit, Shortlist's key reads the resume or embeds the evidence instead, so onboarding never stalls; the refused key is set aside. Runs don't do this: they ask the user to add the key again.
- A key its provider refuses is set aside (status invalid) until it's added again. A key whose credit is used up is skipped until the credit comes back (Exa's on the 1st), then tried again.

## How a person's email is found

No key is needed (`web/shortlist/emails/finder.py`). **Find their work emails** (referrers card) and **Find HR emails** (Email HR card) run one lookup for the company:
- **Domain:** the one saved on the job by an earlier lookup, else an address or link in the job post, else the post's own site, else an earlier lookup for the same company name, else one Exa company search.
- **Sources, at once:** the company's own site, one Exa web search, and an MX check through Google's public DNS. The MX hosts also say who runs the company's mail (Google Workspace, Microsoft 365 or Zoho Mail), which the card mentions next to a guess.
  - **The site:** the usual pages (contact, careers, about, team, `security.txt`) plus up to 30 that its home page and sitemap link to and that are likely to name people (team, leadership, press, contact, blog authors), only as its `robots.txt` allows. Cloudflare-hidden addresses are decoded.
  - **The web:** one Exa "lite" search for pages that quote `@domain` (20 results with their text, about $0.034), GitHub's and LinkedIn's pages left out.
  - Each address found is paired with the name written next to it on the page, when the name fits the address ("Priya Nair, priya@…"). That tells whose it is and how the company's addresses look, even for people not on the card.
  - Never GitHub's commits or pages: GitHub's Acceptable Use Policies forbid using its information for unsolicited email.
- **Per person:** an address published with their name, or one fitting their whole name, is **Public** with a link to where it was seen. Otherwise, if at least 2 public addresses agree on a pattern (and are 60% of them), the pattern gives a **Likely** address, labelled with the pattern and its count; nobody checked it. Everyone found at the company for the user (shown or in reserve) helps tell public addresses apart. Each address goes to one person only.
- **Patterns from sent emails:** the strongest evidence that an address exists is an email that didn't bounce. After sending, the user presses **It bounced** or **No bounce after 30 minutes** under any likely or guessed address (or one they marked sent). Shortlist counts these per domain and form of address (`mail_forms`: domain, form, how many went through and bounced; no address, name or user). A form that went through more often than it bounced, and more often than any other, becomes the domain's pattern when the public addresses show none, for every user. A public pattern that bounced for two people and never went through is dropped. A bounced address gets no follow-up and no new email.
- **Guess their address:** when nothing shows the pattern, a button under each person gives one common form of their name, labelled **Guess**, for the user to test with one email. The forms come in a fixed starting order (firstname@, firstname.lastname@, initial + lastname@, firstnamelastname@, then three more), re-ranked by how many companies Shortlist has seen use each one. That order is a starting point for startups, not a measured statistic. "It bounced" offers **Try another guess** with the next form; one that goes through gives everyone on the card an address in that form. Free: nothing outside Shortlist is asked.
- **Search the web for their email:** under someone the lookup found nothing for, one Exa "lite" search for pages that mention their name and `@domain` (about $0.012). What it finds joins the company's cached addresses, so it can also give the pattern and a likely address to everyone else. 20 a day per user, each person once.
- **Email HR:** the hiring inboxes the company publishes (an address in the job post first), or its general ones if it has none.
- What the sources said is cached 7 days per domain (`company_mail`) for everyone, so a second lookup is free. Exa's part counts against the monthly Exa budget. 10 lookups a day per user, then the user's own Exa key if they added one (20 a day for "Search the web for their email").
- The AI service writes the cold email to each person from the user's template with their first name, reusing the job's checked "why me" line. It gets only an id and a first name, never the address.
- **Open in Gmail** opens a compose window addressed to them with the email filled in; the user sends it. Nothing goes out from Shortlist.

## How the site looks and stays smooth

One dark theme, "Iris", lives in `web/tailwind/input.css`: ink (near-black with a faint violet cast) for surfaces and text, iris (lavender → violet → purple, the logo tile's three stops) for the brand. Type is Geist and Geist Mono, self-hosted in `web/static/fonts` (SIL Open Font License), so no font comes from another site and the CSP stays `font-src 'self'`. The logo is a list narrowing to a spark on the iris tile (`web/static/img/brand`, drawn inline by `templates/includes/logo_tile.html`); "working" anywhere is that list sifting (the `.sift` bars).

A run shows as a timeline of seven stages (read the job, match your evidence, check for deal-breakers, tailor your resume, your review, make the PDF, write your messages), each pending, working, done, waiting for you, stopped or skipped, with one plain line under it. `static/js/run.js` draws it from the run's events alone, so the live stream, the polling fallback and a reload look the same; every event, word for word, stays in a fold below it. A finished run folds its stages behind "Show the steps".

The home page's sample run plays like a short film (static/js/home.js): each stage turns active, then done; the bar fills; the must-haves come in one by one; the score counts up to 82; the run lands on "Ready for your review", rests and plays again. It only plays while the window is on screen in a visible tab, moves only opacity and transform (plus the small score arc), and under reduced motion the page keeps the still frame it was served with.

Long pages fold: **Evidence** lists each entry (a job, a project, Skills) as one row with its line count, and opens to its lines; Settings keeps the five message templates behind one fold; an empty page shows one icon, one line and the next step instead of zeros. Evidence is stored masked, so on the owner's pages a `[URL_n]` goes back in as a small link named by its site ("codechef.com ↗"), and the other tokens as their values; the model still only ever sees the tokens.

Smoothness rules: no backdrop blur on cards or large areas (it repaints on every scroll frame; the header's short strip is the one exception); looping motion only moves transform and opacity; the background glow and grain are one fixed layer painted once; pages cross-fade where the browser supports cross-document view transitions; and with reduced motion nothing loops or slides.

## How an application is tracked

**I applied** on the job page creates the application with the channels used: applied on the site, asked for a referral, emailed someone. The last two are ticked for the user from what they marked sent (**Request sent** on a referrer, **I sent it** on an email), and those go into its history with their own dates.
- A QStash schedule runs the follow-up pass at 10:15 IST. Each open application takes at most one step per run, counted in IST days from applying: day 5 asks "Any reply from {company}?" with a three-button page; days 7 and 14 write follow-ups; day 21 marks it "No response" and lists connection requests still pending.
- Follow-ups go to the people the user reached: an email to each person they emailed (Open in Gmail, "Re:" + the first subject), a LinkedIn message to each referrer who accepted. The AI service's small follow-up graph writes them with the model, on the user's own Gemini key or on Shortlist's key while today's budget lasts (only placeholders, never a name, checked for 60 words and no pressure); otherwise, or when the model's message fails a check, from the user's follow-up template. If they can't be written, the step stays due for the next run.
- Any status the user sets (replied, interview, offer, rejected, withdrawn) stops the automatic steps. **Stats** shows applications, callbacks and the callback rate per channel, the median days to a reply, and a "small sample" note under 20.
- Background work uses Django 6.1's Tasks framework with a QStash backend: `enqueue()` stores a `task_results` row and, after commit, publishes only its id. QStash calls back a signed internal endpoint that runs the row once (idempotent), and every delivery is counted against a daily budget of 250 (the free plan's 1,000 a day is shared with EarlyBird). A nightly clean-up applies the retention rules.

## How EarlyBird's jobs arrive

Only with `EARLYBIRD_ENABLED`. Every 15 minutes a QStash schedule runs one consumer tick. It reads EarlyBird's `jobs.discovered.v1`, `alerts.requested.v1` and `jobs.closed.v1` as the consumer group `shortlist` for up to 25 s or 500 messages, applies each event in its own transaction (idempotent on `processed_events`), and commits the Kafka offsets afterwards. A database lease keeps ticks from overlapping.
- A discovered posting becomes a shared job, keyed by EarlyBird's posting id. An alert for a linked user puts that job in their inbox with EarlyBird's match score; an alert that arrives before its posting waits up to 24 hours. A closed posting is marked closed. A message that can't be read goes to `dead_letters` and the tick goes on. Three unreachable ticks in a row notify the admins once.
- Linking: Settings shows an 8-character code and a Telegram deep link. EarlyBird's bot posts the code back, signed with HMAC-SHA256 over `t.body` (5-minute window), and the accounts are linked. From then on every Shortlist notification also goes to the bot (signed, 3 retries with backoff; a 404 unlinks).
- Auto-prepare (off by default, own Gemini key only, at most 3 a day): an alert at or above the user's chosen score starts a background run. Web publishes it to QStash, which calls the AI service's signed `/internal/runs/{id}/execute`; it runs until the review screen or a question, and QStash's callback tells web to notify the user. A sweep catches a callback that never came.
- **Prepare in Shortlist ↗** on EarlyBird's alert opens `/eb/<posting id>`, which puts the job in the user's inbox. Nothing is sent on the user's behalf.
