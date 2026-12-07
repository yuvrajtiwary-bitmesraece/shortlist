# 7. EarlyBird's Kafka topics are read by a scheduled tick

- **Status:** accepted, Block 10 (2026-12-07)

## Context

EarlyBird publishes discovered jobs, alerts and closed postings to Kafka (Aiven's free plan; all 5 free topics already used). A Kafka consumer is normally a long-running process, which serverless can't host.

## Decision

- Every 15 minutes a QStash schedule runs one **consumer tick** in the web service: it reads `eb.jobs.discovered.v1`, `eb.alerts.requested.v1` and `eb.jobs.closed.v1` (the prefix comes from `KAFKA_TOPIC_PREFIX`) as the consumer group `shortlist` for up to 25 s or 500 messages.
- Each event is applied in its own transaction, idempotent on `processed_events(event_id, consumer)`. Offsets are committed only after the batch is applied.
- A database lease stops two ticks from overlapping. An unreadable message goes to `dead_letters` and the tick goes on. Three failed ticks in a row notify the admins once.
- An alert that arrives before its job waits up to 24 hours in `pending_alerts`.

## Consequences

- Alerts arrive within about 15 minutes, not seconds. That's fine for job applications.
- No new topics, and no always-on process.

## Alternatives considered

- **A webhook from EarlyBird:** would need changes in EarlyBird's delivery path and retries on both sides; Kafka already holds the events.
- **A consumer on a free VM:** another thing to keep alive, with no monitoring.
