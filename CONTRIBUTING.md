# Contributing to Shortlist

Thanks for taking a look. Shortlist has one maintainer, so a little care up front keeps reviews quick and friendly. This page covers how to help, how to set up, and what a pull request needs.

## Ways to help

- **Report a bug.** Use the [bug report form](https://github.com/yuvrajtiwary-bitmesraece/shortlist/issues/new?template=bug_report.yml). Steps to reproduce help more than anything else.
- **Suggest a feature.** Use the [feature form](https://github.com/yuvrajtiwary-bitmesraece/shortlist/issues/new?template=feature_request.yml). For anything bigger than a small fix, open an issue before writing code, so we agree on the approach first.
- **Pick up an issue.** Issues labelled [`good first issue`](https://github.com/yuvrajtiwary-bitmesraece/shortlist/labels/good%20first%20issue) are small and well scoped; [`help wanted`](https://github.com/yuvrajtiwary-bitmesraece/shortlist/labels/help%20wanted) ones are bigger. Comment on the issue so nobody else starts the same work.
- **Teach Shortlist a new job board.** [`web/shortlist/jobs/ats.py`](web/shortlist/jobs/ats.py) reads Greenhouse, Lever, Ashby, ADP and Workday links from their public job data. A new board follows the same pattern.
- **Improve the docs.** If something here or in [`docs/`](docs/) confused you, it will confuse the next person too.

## The promises apply to code too

Shortlist makes users a few promises. A change that breaks one won't be merged, however useful it is:

1. **Nothing invented.** Nothing may put words on a resume or in a message that the user's own evidence doesn't support ([ADR 3](docs/adr/0003-nothing-invented.md)).
2. **Nothing sent on the user's behalf.** Shortlist prepares; the user sends ([ADR 10](docs/adr/0010-nothing-sent-on-the-users-behalf.md)).
3. **Only what a site allows.** No scraping or automating sites whose terms or `robots.txt` forbid it, such as LinkedIn and Naukri. Check a source's terms before you build on it. GitHub data is never used to find email addresses: GitHub's Acceptable Use Policies forbid it.
4. **Free tiers only.** A change can't require a paid plan or a card on any account.
5. **Privacy first.** Contact details are masked before any model call ([ADR 4](docs/adr/0004-mask-contact-details.md)). Keys and personal data never go into logs, traces or error reports.

## Set up

You need Python 3.13 and [`uv`](https://docs.astral.sh/uv/). The two services are separate projects, each with its own `pyproject.toml` and lockfile.

```sh
git clone https://github.com/yuvrajtiwary-bitmesraece/shortlist.git && cd shortlist
uv python install 3.13
cp web/.env.example web/.env
cp ai/.env.example ai/.env
cd web && uv sync && cd ../ai && uv sync && cd ..
uvx pre-commit install   # formats and lints on every commit
```

`LLM_MODE=fake` is the default, so the AI service answers with fixed, made-up data and you don't need a Gemini key.

**A database.** Unit tests don't need one. To run the site or the integration tests, start Postgres with pgvector in Docker:

```sh
docker run -d --name shortlist-db -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=shortlist pgvector/pgvector:pg17
```

The tests find it on their own: `TEST_DATABASE_URL` defaults to `postgres://postgres:postgres@localhost:5432/shortlist`, the same address CI uses. To run the site against it, set `DATABASE_URL` and `DATABASE_URL_MIGRATIONS` in both `.env` files to that address. Running the site is covered in the [README](README.md#run-it-locally), and the real services (Google sign-in, Supabase, Vercel) in the [runbook](docs/runbook.md).

## Before you open a pull request

Run these in each service you changed (`web/` or `ai/`):

```sh
uv run ruff format . && uv run ruff check . && uv run mypy .
uv run pytest -m "not integration"
```

Also check:

- **Templates or JavaScript changed (web)?** Rebuild the stylesheet with `uv run python scripts/tailwind.py build` and commit `web/static/css/app.css`. Tailwind scans JS as well, so even a comment can add a class, and CI fails if the compiled CSS is stale.
- **A model changed?** Add the migration: `uv run python manage.py makemigrations` (add `--skip-checks` if you have no database running).
- **A new source file?** Start it with its copyright and license lines:

  ```python
  # SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
  # SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
  ```

  Use `//` in JavaScript and Typst, and `/* */` in CSS. In a Django template, put both on the first line as one comment with no line break after it: `{# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary · SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 #}`. Prompts sent to the model and third-party files don't get the lines.
- **Integration tests** (anything touching the database) run in CI on Postgres for every pull request. With the Docker database running, `uv run pytest` runs them locally too.

## Commits and pull requests

- **Commit messages** start with the part they touch, then say what changes in plain words, for a person rather than a compiler: `Web: signing in opens Jobs, not the Evidence page`, `AI service: spend fewer Gemini calls`.
- **One change per pull request.** Say what it changes and why, how you tested it, and add a screenshot for anything visible.
- **Tests come with behaviour changes.** A bug fix gets a test that fails without it.
- **CI must be green.** The maintainer reviews and merges; merging to `main` deploys the site.

## License of contributions

Shortlist is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). By opening a pull request, you confirm that:

1. the contribution is your own work, or you have the right to submit it; and
2. it's licensed to everyone under the project's license, and you also grant Yuvraj Tiwary a perpetual, worldwide, non-exclusive, royalty-free, irrevocable license to use, change, sublicense and relicense it, including under commercial terms.

The second part keeps a separate commercial license possible for the project as a whole. If you're not comfortable with it, open an issue to talk it through before you contribute.

The name "Shortlist", the logo and the wordmark aren't licensed to anyone ([TRADEMARKS.md](TRADEMARKS.md)).

## Conduct and security

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md). Please report security problems privately, as [SECURITY.md](SECURITY.md) explains, never in a public issue.
