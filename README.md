<div align="center">

<img src="web/static/img/brand/mark.svg" width="76" alt="Shortlist logo">

# Shortlist

**An AI job-application assistant that only works with what you've actually done.**

Paste a job. See honestly where you stand. Apply with a resume tailored from your own lines,<br>
the right people to ask for a referral, and a follow-up plan. Nothing invented. Nothing sent without you.

[![Live site](https://img.shields.io/badge/live-tryshortlist.vercel.app-8b3ff0?style=flat-square)](https://tryshortlist.vercel.app)
[![Release](https://img.shields.io/github/v/release/yuvrajtiwary-bitmesraece/shortlist?style=flat-square&color=b38bff&label=release)](https://github.com/yuvrajtiwary-bitmesraece/shortlist/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/yuvrajtiwary-bitmesraece/shortlist/ci.yml?branch=main&style=flat-square&label=ci)](https://github.com/yuvrajtiwary-bitmesraece/shortlist/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-PolyForm%20Noncommercial-46434f?style=flat-square)](LICENSE)

[**Try it free**](https://tryshortlist.vercel.app) · [**Try the demo**](https://tryshortlist.vercel.app/demo) · [Watch the walkthrough](https://youtu.be/1CuMwnNoHAo) · [Architecture slides (PDF)](https://drive.google.com/file/d/1GWFAALtaAqFqOoxJVT_LlIRpMCKaVgDe/view) · [Docs](docs/how-it-works.md)

</div>

<br>

<p align="center">
  <img src="docs/images/hero.webp" alt="Shortlist's job page for a Backend Engineer role: a fit score of 88 out of 100 with the verdict Apply, next to the tailored one-page resume" width="100%">
</p>

## Why I built this

Applying for jobs as a student usually comes down to two bad options. Send the same resume everywhere and get ignored, or let an AI "improve" it with skills you don't have and hope nobody asks about them in the interview.

Shortlist is the third option. It reads your resume once and turns every line into evidence. From then on it can only reword what's there: every claim on your tailored resume traces back to something you wrote, and you approve every change before a PDF exists.

It also never acts for you. It finds the people, drafts the messages and plans the follow-ups. You press Send.

## What it does

1. **Your resume becomes evidence.** Upload a PDF. Names, emails, phone numbers and links are masked *before* anything reaches the AI. You confirm what was read, and you can import your public GitHub work too.
2. **A job becomes an honest fit check.** Paste a job post, or a link: Greenhouse, Lever, Ashby, Workday, Workable and ADP links are read straight from their public job data. Every requirement is marked proven, partial or missing, with the evidence it rests on. The score is computed in code, and a deal-breaker (years, seniority, location, a required degree) pauses the run and asks you first.
3. **A one-page resume, checked line by line.** Shortlist picks and rewords only your own lines. Every number and tool is checked against the evidence it cites, then a second model call checks each reworded line. You keep, revert, edit or remove each change, and get a clean one-page PDF.
4. **The right people, and the words to send them.** It starts with your own network, then finds people at the company who could refer you on the public web, plus the hiring inboxes the company publishes. Your LinkedIn note, referral request and cold email are drafted from your templates. **Open in Gmail** fills in a draft; you send it.
5. **Application answers.** Paste a form's questions ("Why do you want to join us?") and get answers from the job post and your evidence, inside the form's word limit.
6. **Follow-ups you won't forget.** **I applied** starts the clock: a reply check on day 5, follow-ups on days 7 and 14, a close on day 21. *Waiting on you* lists what's next, reminders arrive by push notification or a daily email, and **Stats** shows which channel actually gets you callbacks.

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/screen-jobs.webp" alt="The Jobs page: two items waiting on you and a list of jobs with fit scores"><br><sub><b>Jobs.</b> What's waiting on you, and every job's fit at a glance.</sub></td>
    <td width="50%" valign="top"><img src="docs/images/screen-email.webp" alt="A drafted cold email with Open in Gmail and I sent it buttons"><br><sub><b>Messages.</b> Written from your evidence. Sent by you.</sub></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/screen-people.webp" alt="People who could refer you: buttons for your LinkedIn connections at the company, and a Find people button"><br><sub><b>People who could refer you.</b> Your own network first.</sub></td>
    <td width="50%" valign="top"><img src="docs/images/screen-stats.webp" alt="Stats: applications, callbacks, callback rate and median days to a reply, then callback rate by channel"><br><sub><b>Stats.</b> Which channel gets callbacks, with honest sample sizes.</sub></td>
  </tr>
</table>

<sub>Screens from the read-only demo account. The person and companies are made up.</sub>

## Nothing invented

This is the promise the whole project is built around, and it's enforced in four layers ([ADR 3](docs/adr/0003-nothing-invented.md)):

1. **Evidence only.** The model sees your evidence with short ids and must cite them. It picks and rewords your lines; it never writes company names, titles or dates. Ids it wasn't given are dropped, and a "proven" with nothing cited becomes "missing".
2. **Deterministic checks.** Every number and known tech term in a line must appear in the evidence it cites. A line that fails is redrafted, at most twice, then falls back to your original wording.
3. **A model check.** Reworded lines go to Gemini in one batched call with their evidence: does the evidence support this line?
4. **You review.** Each line shows what changed and the evidence behind it. An edit that names something your evidence lacks needs a second, explicit "keep anyway", and the AI service checks it again, so a crafted request can't skip the warning.

In the walkthrough I type "Led a team of 50 engineers" into my own resume. Shortlist flags it as not found in my sources and won't make the PDF until I confirm it myself.

An eval suite of 30 hand-labelled job posts, 5 of them traps (an instruction to "mention Kubernetes" hidden in the post, a deal-breaker, the wrong stack, a non-tech job), checks the agent with a different model as the judge. The thresholds are 0 unsupported claims and 0 injected skills ([details](docs/engineering.md#evals)).

## Watch it

<a href="https://youtu.be/1CuMwnNoHAo"><img src="docs/images/walkthrough.webp" alt="Watch the 30-minute walkthrough on YouTube" width="100%"></a>

One real job, start to finish, in 30 minutes. Short on time? Jump to [the tailored resume](https://youtu.be/1CuMwnNoHAo?t=570) or [the fake-line test](https://youtu.be/1CuMwnNoHAo?t=599).

## How it's built

<img src="docs/images/architecture.png" alt="Architecture: the browser talks to a Django web service and a FastAPI AI service on Vercel in Mumbai; both use Supabase Postgres; only masked text reaches the Gemini API" width="100%">

Two services share one Postgres database ([ADR 1](docs/adr/0001-two-services.md)):

- **`web`** (Django + HTMX) is the site: pages, sign-in, jobs, people, emails and the tracker. It's server-rendered with no JavaScript framework, and it owns every database migration.
- **`ai`** (FastAPI + LangGraph) runs the agent, reads resumes, writes answers and renders the PDF. Keeping LangGraph, Typst and the Gemini SDK out of `web` keeps the site's functions small and quick to start.

A contract test in CI runs every SQL statement of the AI service against the web app's schema, so the two can't drift apart.

<img src="docs/images/agent-graph.png" alt="The agent: 14 LangGraph steps from load_context to finalize, with Gemini calls marked and two steps that wait for the user" width="100%">

The agent is a LangGraph graph whose state is saved in Postgres after every step. A run can stop to ask you about a deal-breaker, or wait on the review screen for a day, and carry on where it left off, even in a new serverless function ([ADR 2](docs/adr/0002-langgraph-with-postgres-checkpoints.md)). A run makes 2 to 9 model calls. The score, the critic, the claim checks and the page fitting are plain code, and progress streams to the page live over SSE.

More: [how each part works](docs/how-it-works.md) · [12 architecture decisions](docs/adr/README.md) · [the architecture slides](https://drive.google.com/file/d/1GWFAALtaAqFqOoxJVT_LlIRpMCKaVgDe/view) · [engineering notes](docs/engineering.md)

### Stack

| Part | Choice |
|---|---|
| Web | Django 6.1, HTMX 2.0, Tailwind CSS 4.3 (no JavaScript build step), Google sign-in with django-allauth |
| AI service | FastAPI, LangGraph 1.2 with Postgres checkpoints, the google-genai SDK |
| Models | Gemini 3.5 Flash-Lite, falling back to 3.1 Flash-Lite, 3.6 Flash and 3 Flash preview; Gemini Embedding 2 (768 dimensions) |
| Data | Supabase Postgres with pgvector (HNSW) and full-text search, merged by reciprocal rank fusion; Supabase Storage for private PDFs |
| PDF | Typst with the XCharter typeface |
| People and email search | Exa, plus public company pages (as robots.txt allows) and DNS |
| Background work | Vercel Cron for 3 daily jobs; Django Tasks, with a QStash backend built in |
| Reminders | Web Push (VAPID, no push account needed) and a daily email over Gmail SMTP |
| Hosting | Vercel Hobby, both services in Mumbai (`bom1`), Python 3.13 |
| Quality | ruff, mypy, pytest on Postgres, CodeQL, Dependabot, pip-audit, evals, a Docker smoke test |

### Runs entirely on free tiers

No card on any account, and billing is never turned on.

| Service | Used for | How it stays free |
|---|---|---|
| Vercel Hobby | Both services, 3 daily cron jobs | Only the service that changed deploys |
| Supabase Free | Postgres with pgvector, private PDFs | A nightly clean-up applies retention rules |
| Gemini API | Every model call and embedding | 2 free runs per user, then their own free key |
| Exa | People and email search | $10 of credit a month, paced by the day, then their own free key |
| Gmail SMTP, Web Push | Reminders | No paid mail service, no push account |
| GitHub Actions | CI, CodeQL, evals, the Docker smoke test | Free for public repositories |

Your own keys are encrypted at rest, shown only by their last 4 characters, and never logged or sent to the browser.

## Run it locally

You need Python 3.13 and [`uv`](https://docs.astral.sh/uv/). Account setup for the real services (Google Cloud, AI Studio, Supabase, Vercel) is in [the runbook](docs/runbook.md).

```sh
git clone https://github.com/yuvrajtiwary-bitmesraece/shortlist.git && cd shortlist
uv python install 3.13
cp web/.env.example web/.env   # fill in the values (runbook section 1)
cp ai/.env.example ai/.env
```

**web** on http://localhost:8000:

```sh
cd web
uv sync
uv run python manage.py migrate
uv run python manage.py runserver
uv run python scripts/tailwind.py watch   # in a second terminal, while you edit templates
```

**ai** on http://localhost:8001:

```sh
cd ai
uv sync
uv run python -m shortlist_ai.setup_db --check   # once: LangGraph's checkpoint tables
uv run uvicorn shortlist_ai.app:app --port 8001 --reload --loop asyncio:SelectorEventLoop
```

Good to know:

- With `LLM_MODE=fake` (the default) the AI service answers with a fixed, made-up profile, job and fit report, so every page works without a Gemini key.
- `manage.py` commands need a reachable Postgres, because Django's checks ask it for its version. Offline, add `--skip-checks` to `makemigrations`.
- On Windows, keep `--loop asyncio:SelectorEventLoop`: psycopg's async mode can't use Windows' default event loop.

## Tests and CI

```sh
uv run pytest -m "not integration"                                   # in web/ or ai/: no database needed
uv run ruff format --check . && uv run ruff check . && uv run mypy .
```

Every pull request runs, for each service: format, lint, types, unit tests, integration tests on Postgres (`pgvector/pgvector:pg17`), a migration check, a compiled-CSS check and `pip-audit`. CodeQL scans every PR, a Docker smoke test walks the demo and runs a full fake application to a PDF, and the evals run on changes to `ai/` once the Gemini key secret is set. Details are in [docs/engineering.md](docs/engineering.md).

## Project layout

```text
shortlist/
├── web/                  Django site: shortlist/<app> for jobs, profiles, runs, referrers, emails, tracker...
├── ai/                   FastAPI service: shortlist_ai/ holds the agent graph, resume reading and the PDF
│   └── evals/            30 labelled job posts, the judge and the metrics
├── docs/                 how it works, architecture decisions, runbook, privacy, engineering notes
├── .github/              CI, CodeQL, the Docker smoke test, evals, issue and PR templates
└── docker-compose.yml    the whole stack with fake AI, used by CI's smoke test
```

## Privacy

- Contact details are masked before anything reaches Gemini, and put back only where you see them: the confirm screen and your PDF. On Gemini's free tier Google may use what's sent to improve its products, and the privacy page says so.
- No Gmail permissions: sign-in asks only for your name and email. Shortlist never reads your inbox and never sends anything for you.
- LinkedIn is never scraped or automated. Shortlist gives you links and text, and you do the rest.
- **Download my data** gives you everything as JSON. **Delete everything** removes your account, PDFs and run history.

Full details: [docs/privacy.md](docs/privacy.md), also on the site at `/privacy`.

## Limitations

- **Free-tier quotas.** When Shortlist's daily Gemini budget runs out, free runs wait for the reset at midnight Pacific. Your own free key isn't affected.
- **Some job sites can't be read.** LinkedIn and Naukri don't allow other sites to read their posts, so you paste the text instead.
- **Public profiles go stale.** People change jobs; check a profile before you reach out.
- **No sending, by design.** Open in Gmail prefills a draft and you send it.
- **One resume template**, in English.
- **Masking is pattern-based.** It can miss an unusual format, such as a phone number written out in words.

## Roadmap

Ideas for after v1, built only when there's a need:

- An MCP server, so assistants can search your evidence and list your follow-ups.
- More resume templates, and a cover-letter writer.
- One-click Gmail sending with the PDF attached, if the project gets its own domain (it needs Google's review).
- Gemini context caching for long job posts, if quotas get tight.

## Feedback

Shortlist is a personal project and doesn't take code contributions, so every line of it is mine. Bug reports and ideas are very welcome, though: open an [issue](https://github.com/yuvrajtiwary-bitmesraece/shortlist/issues/new/choose), and please follow the [Code of Conduct](CODE_OF_CONDUCT.md). Found a security problem? Report it privately ([SECURITY.md](SECURITY.md)). More in [CONTRIBUTING.md](CONTRIBUTING.md).

Release history is in [CHANGELOG.md](CHANGELOG.md).

## License

Shortlist is **source-available, not open source.** The code is under the [PolyForm Noncommercial License 1.0.0](LICENSE): you may read it, run it, change it and share it for noncommercial purposes, such as personal study, research, hobby projects, and use by schools, charities and public bodies. Selling it, running it as a commercial service, or any other commercial use needs a separate license from the author.

Every copy and fork must keep the license and its `Required Notice:` lines, including the copyright line. Each source file starts with its copyright and license lines. The name "Shortlist", the logo and the wordmark are not licensed at all, so a fork must be renamed ([TRADEMARKS.md](TRADEMARKS.md)).

**Third-party parts keep their own licenses:** htmx (`web/static/js/htmx.min.js`, Zero-Clause BSD), the Geist fonts (`web/static/fonts`, SIL Open Font License), XCharter (`ai/shortlist_ai/pdf/fonts`, its licence file is next to it), the Tailwind CSS base in the compiled stylesheet (MIT), and every Python dependency under its own license.

For a commercial license or any other permission, contact Yuvraj Tiwary through [GitHub](https://github.com/yuvrajtiwary-bitmesraece).

---

<div align="center">
<sub>Designed and built by <a href="https://github.com/yuvrajtiwary-bitmesraece"><b>Yuvraj Tiwary</b></a>. If Shortlist helps your job hunt, I'd love to hear about it.</sub>
</div>
