# 8. Live progress: SSE with a polling fallback

- **Status:** accepted, Block 3 (2026-12-06)

## Context

A run takes tens of seconds and the user should see each step. The AI service needs an `Authorization` header; the browser's `EventSource` can't send one. Connections on mobile networks drop.

## Decision

- The browser starts a run with `fetch()` and reads the Server-Sent Events with a stream reader, so it can send the 10-minute bearer token.
- Every event is also written to `run_events` with a sequence number.
- If the stream breaks while a run exists, the page switches to HTMX polling of `/runs/<id>/events?after=<seq>` every 1.5 s until the run stops. Text from the AI service's stream is only ever set with `textContent`; the polling fallback swaps in HTML rendered (and auto-escaped) by Django's templates.

## Consequences

- A reload or a second tab picks up a run in progress from the database.
- The run segment runs in its own task, so a disconnecting browser doesn't cancel it in code. Whether Vercel keeps the function alive after the browser leaves is not yet checked (spec deltas).

## Alternatives considered

- **WebSockets:** Vercel Functions support them now ([Python included](https://vercel.com/changelog/websocket-support-is-now-available-for-python-functions); public beta from June 2026, since generally available), but a connection still ends at the function's maximum duration (300 s on Hobby) and stays on one instance. Progress only flows one way, so SSE over plain HTTP, with a bearer token and the polling fallback, is enough.
- **Polling only:** simpler, but slower to feel and more requests.
