# 11. A read-only demo instead of a public sandbox

- **Status:** accepted, Block 13 (2026-12-07)

## Context

Interviewers and visitors should see Shortlist working without a Google account, a resume or a key. Previews can't use Google sign-in (redirect URLs are fixed). A demo must not spend API credits or change shared data.

## Decision

- One shared, made-up account (`demo@shortlist.invalid`), signed into by a CSRF-protected `POST /demo`, built on the first visit and rebuilt after a week.
- `DemoMiddleware` refuses writes before any view runs, runs every read in a transaction that's rolled back, and sets a context variable that makes every outside client raise before sending.
- Pages that would call the AI service show what's stored instead. The PDF link opens a static sample rendered by the real renderer.

## Consequences

- The demo is instant and costs nothing, but it's frozen: a visitor can't run a new check. The demo page says so ("nothing you do there is saved or sent").
- New outside clients must call `outside.guard()` first; a test checks that nothing leaves during demo pages.

## Alternatives considered

- **A sandbox account per visitor:** fresh data, but it would need cleanup and would spend LLM quota on strangers.
- **Screenshots or a video only:** nothing to click.
