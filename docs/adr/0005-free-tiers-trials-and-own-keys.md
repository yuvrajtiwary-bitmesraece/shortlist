# 5. Free tiers only: trials, then each user's own key

- **Status:** accepted, Blocks 6, 7 and 9

## Context

Shortlist must run with no credit card on any service. Gemini's free tier is limited per Google Cloud project (requests per minute and per day), PDL gives 100 credits a month, Hunter 50, QStash 1,000 messages a day shared with EarlyBird.

## Decision

- **Gemini:** every new account gets **2 free runs** on Shortlist's key, under an app-wide daily budget (400 LLM requests and 800 embedding requests a day; one embedding request is a batch of up to 100 texts) and at most 2 concurrent runs. A run that fails is refunded. After that, the user adds their own free Gemini key; runs on it don't touch the app's budget.
- **PDL and Hunter:** only on the user's own key. Each button shows its cost and the credits left before anything is spent; a referrer search never costs more than 5 credits, and results are kept so asking again is free.
  - *Update 2026-12-08: both removed. They refuse personal and college email addresses at sign-up, so students couldn't get a key. People search and email lookups now run on Shortlist's Exa key (a few free a day per user, inside a monthly budget), then on the user's own free Exa key, which needs only a Google sign-in and no card.*
- **Keys** are encrypted with MultiFernet, shown only by their last 4 characters, tested with a free call, never logged, never sent to the browser or the LLM, and deletable.
- **QStash:** a budget of 250 messages a day (`QSTASH_DAILY_BUDGET`). Deliveries received are counted per UTC day in `qstash_usage_daily`; past the budget, each admin gets one in-app warning that day. Nothing is blocked: the hard limit is QStash's own 1,000 a day, shared with EarlyBird.

## Consequences

- A visitor can try the full flow twice with no setup, then needs a 2-minute key setup (with a guided page) to continue.
- Quotas reset at midnight Pacific time, which is 1:30 pm IST (12:30 pm during US daylight time); the UI shows the time.

## Alternatives considered

- **Only bring-your-own-key:** too much friction before the first result.
- **Only the app's key:** one enthusiastic user would exhaust the day for everyone.
