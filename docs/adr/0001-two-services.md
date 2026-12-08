# 1. Two services: Django for the site, FastAPI for AI

- **Status:** accepted, Block 1 (2026-12-06)

## Context

Shortlist has ordinary web pages (sign-in, forms, lists, a tracker) and AI work: LLM calls, a stateful agent, embeddings, PDF rendering, and progress streamed live to the browser. Both run on Vercel's free plan as serverless functions, where bundle size and cold starts matter.

## Decision

Two Vercel projects from one repository, sharing one Postgres:

- **`web`: Django 6.1.** Pages with HTMX, sign-in (allauth, Google), the ORM and **every Django migration**, sessions, CSRF, CSP, the admin, the Tasks framework. No AI libraries.
- **`ai`: FastAPI.** Every LLM call, the LangGraph agent, embeddings, Typst. It uses plain SQL (psycopg 3, async) on the few tables it touches. A CI contract test runs each of those statements against web's migrated schema.
- **Trust between them:** the browser gets a 10-minute JWT from `POST /ai/token` (CSRF-protected) and calls the AI service directly for streaming. Web calls the AI service with 2-minute service tokens.
- **Who does what with keys and budgets:** the AI service enforces Gemini key routing, trials and the app's daily LLM budget; web reads the same numbers to show them before a run. Web stores the encrypted keys, calls PDL and Hunter with the user's own keys, tracks their credits, and counts the QStash budget. *(Update 2026-12-08: PDL and Hunter are gone. Web calls Exa, with Shortlist's key and then the user's own, and counts its monthly budget.)*

## Consequences

- The web project stays small and starts fast. The heavy imports (LangChain, typst, google-genai) load only in `ai`.
- One schema owner means no migration conflicts. The exception is LangGraph's own checkpoint tables, which the `ai` build step creates with `python -m shortlist_ai.setup_db` (LangGraph tracks its own migrations). The cost is that an `ai` SQL change can break when web's schema moves; the contract test catches that in CI.
- Two deployments, two sets of environment variables, two Sentry projects to keep in step.

## Alternatives considered

- **One Django app with async views for streaming:** simpler to deploy, but every page would carry the AI libraries, and Django's async streaming on serverless is less natural than FastAPI's.
- **One FastAPI app with a frontend framework:** we'd lose Django's admin, auth, forms, CSRF and migrations, and write them again.
