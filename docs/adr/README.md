# Architecture decisions

Short records of the choices that shape Shortlist: the context, what we decided, what it costs, and what we didn't do. Newer facts that differ from the spec are in [`../spec-deltas.md`](../spec-deltas.md).

| # | Decision |
|---|---|
| [1](0001-two-services.md) | Two services: Django for the site, FastAPI for AI |
| [2](0002-langgraph-with-postgres-checkpoints.md) | The agent is a LangGraph graph with Postgres checkpoints |
| [3](0003-nothing-invented.md) | Nothing invented: every line cites evidence |
| [4](0004-mask-contact-details.md) | Contact details never reach the LLM |
| [5](0005-free-tiers-trials-and-own-keys.md) | Free tiers only: trials, then each user's own key |
| [6](0006-background-work-with-qstash.md) | Background work: Django Tasks with a QStash backend |
| [7](0007-kafka-consumer-as-a-scheduled-tick.md) | EarlyBird's Kafka topics are read by a scheduled tick |
| [8](0008-live-progress-sse-with-polling-fallback.md) | Live progress: SSE with a polling fallback |
| [9](0009-typst-for-the-pdf.md) | The resume PDF is rendered with Typst |
| [10](0010-nothing-sent-on-the-users-behalf.md) | Nothing is sent on the user's behalf |
| [11](0011-read-only-demo.md) | A read-only demo instead of a public sandbox |
| [12](0012-docker-in-ci-only.md) | Docker exists, but only CI runs it |
