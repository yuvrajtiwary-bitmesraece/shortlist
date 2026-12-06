# Shortlist

Shortlist turns a job post into an honest, tailored application in minutes (fit check, one-page resume, people to ask for a referral, messages and an email ready to send), then tracks what happens so you learn what gets you callbacks.

> **Status:** under construction. Block 0 (accounts and local setup) is in progress. See [docs/shortlist-spec.md](docs/shortlist-spec.md) for the full spec and [docs/interview-notes.md](docs/interview-notes.md) for build notes.

## Repository layout

| Folder | What it is |
|---|---|
| `web/` | Django 6.1 site: pages, sign-in, profiles, jobs, tracker (Vercel project 1) |
| `ai/` | FastAPI service: every LLM call, the LangGraph agent, PDF rendering (Vercel project 2) |
| `docs/` | Spec, runbook, privacy, ADRs, interview notes |

## Local development (no Docker)

Prerequisites: Python 3.13 and [`uv`](https://docs.astral.sh/uv/).

```sh
uv python install 3.13
cp web/.env.example web/.env   # then fill in the dev values
cp ai/.env.example ai/.env
```

First-time account setup (Google Cloud, AI Studio, Supabase, GitHub, Vercel) is in [docs/runbook.md](docs/runbook.md).

Run commands for each service will be added as the services are built.

## License

MIT
