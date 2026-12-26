# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What /status shows (spec 3.18): for staff only, numbers only, no personal data.

- Shortlist's own Gemini key today (Pacific day, when Google's free counts reset):
  generation and embedding requests against APP_DAILY_LLM_BUDGET and
  APP_DAILY_EMBED_BUDGET, plus how many requests users' own keys made.
- QStash messages today (UTC day) against QSTASH_DAILY_BUDGET.
- EarlyBird: the last good Kafka poll, the lag it left, failures in a row, pending
  alerts and dead letters.
- Runs over the last 7 days: the failure rate and how long users waited for the
  first stop (the review screen, a question, or the end), at p50 and p95.
- Tasks that failed in the last 24 hours, or have waited more than an hour.
- Exa calls that failed, by kind, over the last 7 days.
"""

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.db.models import Count, Min, Q, Sum

from shortlist.common import pacific
from shortlist.integrations.earlybird.models import ConsumerState, DeadLetter, PendingAlert
from shortlist.runs.models import LlmUsageDaily, Run, RunEvent
from shortlist.tasks.models import QStashDay, TaskRecord

from .models import ProviderErrorDay

WINDOW = timedelta(days=7)
MAX_DURATIONS = 5000  # newest runs only, to keep the page quick
STOPS = (RunEvent.Type.AWAITING_INPUT, RunEvent.Type.COMPLETED, RunEvent.Type.ERROR)
STUCK_AFTER = timedelta(hours=1)
KAFKA_STALE_AFTER = timedelta(minutes=40)  # the consumer runs every 15 minutes


@dataclass(frozen=True)
class Meter:
    label: str
    used: int
    limit: int
    note: str = ""

    @property
    def percent(self) -> int:
        return min(100, round(100 * self.used / self.limit)) if self.limit > 0 else 0

    @property
    def tone(self) -> str:
        if self.limit > 0 and self.used >= self.limit:
            return "over"
        return "warn" if self.percent >= 80 else "ok"


@dataclass(frozen=True)
class RunStats:
    started: int = 0
    finished: int = 0  # reached a stop: review screen, question, completed, failed, stopped
    failed: int = 0
    p50_s: float | None = None
    p95_s: float | None = None

    @property
    def failure_percent(self) -> float | None:
        return round(100 * self.failed / self.finished, 1) if self.finished else None

    @property
    def p50_label(self) -> str:
        return duration_label(self.p50_s)

    @property
    def p95_label(self) -> str:
        return duration_label(self.p95_s)


@dataclass
class Kafka:
    enabled: bool
    last_ok_at: datetime | None = None
    lag: int | None = None
    failures: int = 0
    last_error: str = ""
    stale: bool = False
    pending_alerts: int = 0
    oldest_pending: datetime | None = None
    dead_letters: int = 0
    dead_letters_24h: int = 0
    recent_dead_letters: list[dict[str, Any]] = field(default_factory=list)


def duration_label(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile: a value that actually happened."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def usage(now: datetime) -> list[Meter]:
    embedding = Q(model__contains="embedding")
    rows = LlmUsageDaily.objects.filter(pacific_date=pacific.today(now))
    app = rows.filter(key_owner=LlmUsageDaily.APP).aggregate(
        llm=Sum("requests", filter=~embedding, default=0),
        embed=Sum("requests", filter=embedding, default=0),
    )
    own = rows.exclude(key_owner=LlmUsageDaily.APP).aggregate(
        requests=Sum("requests", default=0), keys=Count("key_owner", distinct=True)
    )
    qstash = QStashDay.objects.filter(day=now.astimezone(UTC).date()).first()
    reset = f"Resets {pacific.reset_label(now)}."
    meters = [
        Meter("Gemini generation (Shortlist's key)", int(app["llm"]),
              settings.APP_DAILY_LLM_BUDGET, reset),
        Meter("Gemini embeddings (Shortlist's key)", int(app["embed"]),
              settings.APP_DAILY_EMBED_BUDGET,
              f"Every line counts as one, as Google does. Used up, runs go by words. {reset}"),
        Meter("QStash messages (UTC day)", qstash.messages if qstash else 0,
              settings.QSTASH_DAILY_BUDGET, "Shared with EarlyBird's free plan."),
    ]  # fmt: skip
    if own["requests"]:
        keys = int(own["keys"])
        note = f"{keys} key{'' if keys == 1 else 's'} used today, each with its own limits."
        meters.append(Meter("Users' own Gemini keys", int(own["requests"]), 0, note))
    return meters


def runs(now: datetime) -> RunStats:
    recent = Run.objects.filter(kind=Run.Kind.APPLICATION, created_at__gte=now - WINDOW)
    counts = recent.aggregate(
        started=Count("id"),
        finished=Count("id", filter=~Q(status__in=Run.ACTIVE)),
        failed=Count("id", filter=Q(status=Run.Status.FAILED)),
    )
    stops = (
        recent.annotate(first_stop=Min("events__created_at", filter=Q(events__type__in=STOPS)))
        .filter(first_stop__isnull=False)
        .order_by("-created_at")
        .values_list("created_at", "first_stop")[:MAX_DURATIONS]
    )
    waits = [max(0.0, (stop - start).total_seconds()) for start, stop in stops]
    return RunStats(
        started=counts["started"],
        finished=counts["finished"],
        failed=counts["failed"],
        p50_s=percentile(waits, 0.5),
        p95_s=percentile(waits, 0.95),
    )


def kafka(now: datetime) -> Kafka:
    state = ConsumerState.objects.filter(name=ConsumerState.NAME).first()
    enabled = bool(settings.EARLYBIRD_ENABLED and settings.KAFKA_BOOTSTRAP_SERVERS)
    pending = PendingAlert.objects.aggregate(n=Count("pk"), oldest=Min("received_at"))
    letters = DeadLetter.objects.aggregate(
        n=Count("pk"), day=Count("pk", filter=Q(created_at__gte=now - timedelta(days=1)))
    )
    recent = DeadLetter.objects.order_by("-created_at").values(
        "topic", "partition", "offset", "error", "created_at"
    )[:5]
    last_ok = state.last_ok_at if state else None
    return Kafka(
        enabled=enabled,
        last_ok_at=last_ok,
        lag=state.lag if state else None,
        failures=state.failures if state else 0,
        last_error=state.last_error if state else "",
        stale=enabled and (last_ok is None or now - last_ok > KAFKA_STALE_AFTER),
        pending_alerts=pending["n"],
        oldest_pending=pending["oldest"],
        dead_letters=letters["n"],
        dead_letters_24h=letters["day"],
        recent_dead_letters=[dict(row) for row in recent],
    )


def tasks(now: datetime) -> dict[str, Any]:
    failed = TaskRecord.objects.filter(
        status=TaskRecord.Status.FAILED, finished_at__gte=now - timedelta(days=1)
    )
    stuck = TaskRecord.objects.filter(
        status__in=(TaskRecord.Status.READY, TaskRecord.Status.RUNNING),
        enqueued_at__lt=now - STUCK_AFTER,
    ).filter(Q(run_after__isnull=True) | Q(run_after__lt=now - STUCK_AFTER))
    by_task = failed.values("task_path").annotate(n=Count("id")).order_by("-n", "task_path")[:8]
    return {
        "failed_24h": failed.count(),
        "stuck": stuck.count(),
        "failed_by_task": [
            {"task": row["task_path"].rsplit(".", 1)[-1], "n": row["n"]} for row in by_task
        ],
    }


def provider_errors(now: datetime) -> list[dict[str, Any]]:
    rows = (
        ProviderErrorDay.objects.filter(day__gte=(now - WINDOW).date())
        .values("provider", "kind")
        .annotate(n=Sum("count"))
        .order_by("provider", "-n", "kind")
    )
    return [
        {
            "provider": {"exa": "Exa"}.get(r["provider"], r["provider"]),
            "kind": r["kind"].replace("_", " "),
            "n": r["n"],
        }
        for r in rows
    ]


def collect(now: datetime) -> dict[str, Any]:
    return {
        "now": now,
        "meters": usage(now),
        "runs": runs(now),
        "kafka": kafka(now),
        "tasks": tasks(now),
        "provider_errors": provider_errors(now),
        "version": settings.GIT_SHA,
    }
