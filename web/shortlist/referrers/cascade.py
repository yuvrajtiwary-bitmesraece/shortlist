"""Fill the slots step by step, and stop when they're full (spec 3.9).

Each step asks PDL for exactly as many people as there are empty slots (and no more
than the credits left), so a search never spends more than 5 credits. The relaxed pass
runs only if slots are still empty after the first. An error or a slow PDL stops the
search, but whoever was already found is kept: their credits are spent.

Pure: the PDL call and the clock come in as arguments, so tests run without HTTP.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import query as q
from .pdl import PDLError, SearchResult

Fetch = Callable[[dict[str, Any], int], SearchResult]

DEADLINE_S = 20.0  # stop starting new steps after this long (web requests time out)


@dataclass(frozen=True)
class Found:
    person: dict[str, Any]
    facts: q.Facts
    bucket: str
    step: str


@dataclass
class Outcome:
    found: list[Found] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    credits_used: int = 0
    credits_left: int | None = None
    error: PDLError | None = None
    stopped_early: bool = False


def run(
    t: q.Target,
    fetch: Fetch,
    *,
    slots: int = q.SLOTS,
    alumni_taken: int = 0,
    exclude: set[str] | None = None,
    budget: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    deadline_s: float = DEADLINE_S,
) -> Outcome:
    """`alumni_taken`: alumni already on the list (for the cap of 3). `exclude`: PDL ids
    already shown for this job. `budget`: credits left, when PDL has told us."""
    out = Outcome()
    shown = set(exclude or ())
    started = clock()
    passes = ((q.RECENT_DAYS, q.steps(t)), (q.RELAXED_DAYS, [q.relaxed_step(t)]))
    for verified_days, plan in passes:
        for step in plan:
            remaining = slots - len(out.found)
            if remaining <= 0:
                return out
            size = remaining
            if step.cap is not None:
                size = min(size, step.cap - alumni_taken)
            if budget is not None:
                left = budget - out.credits_used
                if left <= 0:
                    return out
                size = min(size, left)
            if size <= 0:
                continue
            if clock() - started > deadline_s:
                out.stopped_early = True
                return out
            body = q.query(step, t, verified_days=verified_days, exclude=shown)
            try:
                result = fetch(body, size)
            except PDLError as exc:
                out.error = exc
                return out
            out.credits_used += result.credits_spent
            if result.credits_left is not None:
                out.credits_left = result.credits_left
            out.steps.append(
                {
                    "step": step.name,
                    "verified_days": verified_days,
                    "size": size,
                    "returned": len(result.people),
                }
            )
            for person in result.people[:size]:
                facts = q.facts(person, t)
                if not facts.id or facts.id in shown:
                    continue
                shown.add(facts.id)
                bucket = step.bucket or q.classify(
                    facts, t, alumni_room=alumni_taken < q.ALUMNI_CAP
                )
                if bucket == q.ALUMNI:
                    alumni_taken += 1
                out.found.append(Found(person, facts, bucket, step.name))
    return out
