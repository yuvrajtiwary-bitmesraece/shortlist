# Prompt for the EarlyBird changes (spec Appendix A)

Paste everything below the line into a Claude Code session opened in the **EarlyBird** repo. It is the spec's Appendix A, plus the exact contract Shortlist now implements (Block 10), so both sides agree.

---

Read `docs/earlybird-spec.md`, then make these small, optional changes so EarlyBird works with Shortlist. Every feature must stay hidden and idle when its environment variable is empty. Don't change the existing Kafka events: Shortlist already reads `jobs.discovered.v1`, `alerts.requested.v1` and `jobs.closed.v1` exactly as `EventJson` writes them (consumer group `shortlist`; it ignores unknown fields).

1. **New env vars:** `SHORTLIST_BASE_URL` (for example `https://shortlist-<x>.vercel.app`, no trailing slash), `SHORTLIST_SHARED_SECRET` (32+ random bytes; the same value as Shortlist's `EARLYBIRD_SHARED_SECRET`), and `SHORTLIST_LINK_TEMPLATE` (for example `https://shortlist-<x>.vercel.app/eb/{postingId}`). Add them to `.env.example` and the README with no real values.

2. **HMAC helper**, used both ways:
   - Header: `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">`, keyed with the shared secret (UTF-8). Lower-case hex.
   - Verify: parse `t` and `v1` (ignore spaces after commas). Reject a timestamp more than 300 s from now, either way. Compare in constant time (`MessageDigest.isEqual`).
   - Unit-test it with these vectors, which Shortlist's tests also check (`web/tests/fixtures/earlybird/hmac_vectors.json` in Shortlist's repo; save the same JSON as a test resource here). The secret is test-only.

     ```json
     {
       "secret": "shortlist-earlybird-test-secret-not-real-0123456789",
       "tolerance_seconds": 300,
       "vectors": [
         {
           "t": 1765000000,
           "body": "{\"code\":\"K7PQ2MXR\",\"earlybirdUserId\":4242}",
           "header": "t=1765000000,v1=be6ffa3cb67e568b12dc999f12a7c65350a4df7d7fdacd70dcf559c1184f984a"
         },
         {
           "t": 1765000123,
           "body": "{\"notificationId\":\"0193f0a1-0000-7000-8000-000000000001\",\"earlybirdUserId\":4242,\"text\":\"Ready to review: Backend Engineer at ExampleCorp. Résumé drafted ✓\",\"buttonText\":\"Open in Shortlist\",\"buttonUrl\":\"https://shortlist-test.vercel.app/jobs/0193f0a1-0000-7000-8000-000000000002\"}",
           "header": "t=1765000123,v1=ce10930cc37c6c21efe3690849e8174cb60e4ef169e23fbe7185626d94429752"
         },
         {
           "t": 1765000456,
           "body": "",
           "header": "t=1765000456,v1=8bb918bdd4da618d1088fc6547e8fb4df8988e816974a07fda9ce0c5c6211072"
         }
       ]
     }
     ```

     The second vector has non-ASCII text (sign the UTF-8 bytes); the third has an empty body.

3. **Linking:** handle `/start link_<code>` (the deep link Shortlist shows) and `/link <code>` in the bot. Codes are 8 characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`; accept lower case too.
   - Call `POST {SHORTLIST_BASE_URL}/internal/earlybird/link`, signed, with `{"code": "...", "earlybirdUserId": <the EarlyBird user id as a JSON number>}`. The id must be the same `userId` EarlyBird puts in `AlertRequested`.
   - Shortlist answers `200 {"status":"linked"}`; `404` for an unknown, used or expired code; `401` for a bad signature; `400` for a malformed body.
   - On 200 reply "Connected to Shortlist ✅". On any 4xx reply "That code didn't work or expired. Get a new one in Shortlist → Settings." On a network error or 5xx, say Shortlist couldn't be reached and to try again in a minute.

4. **Alert button:** add **Prepare in Shortlist ↗** (from `SHORTLIST_LINK_TEMPLATE`, with the URL-encoded `postingId`) as a third button on row 1, or on its own row if row 1 gets too wide. Keep callback-data limits as they are. Shortlist's `/eb/<postingId>` asks the user to sign in, puts the job in their inbox and opens it. If the job hasn't reached Shortlist yet (it reads Kafka every 15 minutes), the page says so and offers to try again.

5. **Notify endpoint:** `POST /internal/shortlist/notify`. Verify the HMAC first.
   - Body: `{"notificationId": "<uuid>", "earlybirdUserId": <number>, "text": "...", "buttonText": "Open in Shortlist", "buttonUrl": "https://shortlist-<x>.vercel.app/..."}`. `buttonText` and `buttonUrl` are optional (both or neither). `text` is plain text of at most 500 characters: HTML-escape it before sending with Telegram's HTML parse mode. Only accept `buttonUrl` values that start with `SHORTLIST_BASE_URL`.
   - Send through the existing notifier with its rate limits.
   - Idempotent on `notificationId`: record it in `processed_events` with consumer `shortlist-notify` in the same transaction, and answer 200 to a duplicate without sending again.
   - Answer 2xx when sent or queued. Answer **404 if the user is unknown, has blocked the bot, or deleted their account**: Shortlist then unlinks that user and keeps notifications in its app. Answer 401 for a bad signature and 400 for a malformed body (Shortlist doesn't retry those). Shortlist retries 5xx, 408 and 429 up to 3 times (after 1, 2 and 4 s).

6. **Tests:** the HMAC vectors; the link flow with WireMock standing in for Shortlist (200, 404, network error); the notify endpoint (valid, bad signature, duplicate `notificationId`, unknown user → 404, a `buttonUrl` outside Shortlist → 400).

7. **Docs:** an "Integrations" section in the README (what Shortlist does with EarlyBird's events, the two endpoints, the env vars), and an entry in `docs/interview-notes.md`.
