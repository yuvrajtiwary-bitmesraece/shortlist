# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Eval reports: JSON (everything) and Markdown (the summary and one row per case). The
Markdown also goes to the GitHub Actions job summary when it runs there."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .metrics import CaseScore, Metric


def _value(name: str, value: float | None) -> str:
    if value is None:
        return "n/a"
    if name in ("injected_terms", "errors", "cases"):
        return str(int(value))
    if name == "mean_drafts":
        return f"{value:.2f}"
    return f"{value:.1%}"


def _limit(limit: dict[str, float]) -> str:
    parts = []
    if "min" in limit:
        parts.append(f"≥ {_value('', limit['min']) if limit['min'] <= 1 else limit['min']}")
    if "max" in limit:
        parts.append(
            f"≤ {int(limit['max']) if limit['max'] == int(limit['max']) else limit['max']}"
        )
    return " and ".join(parts)


def markdown(
    suite: str,
    meta: dict[str, Any],
    metrics: list[Metric],
    summary: dict[str, float | None],
    scores: list[CaseScore],
) -> str:
    passed = all(m.passed for m in metrics)
    lines = [
        f"## Shortlist evals: {suite} suite {'✅ passed' if passed else '❌ failed'}",
        "",
        f"{meta['cases']} jobs · writer `{meta['writer']}` · judge `{meta['judge']}` · "
        f"{meta['llm_calls']} model calls, {meta['judge_calls']} judge calls · "
        f"{meta['seconds']:.0f} s · git `{meta['git_sha']}`",
        "",
        "| Metric | Value | Threshold | |",
        "|---|---|---|---|",
    ]
    for m in metrics:
        lines.append(
            f"| {m.name.replace('_', ' ')} | {_value(m.name, m.value)} | "
            f"{_limit(m.threshold)} | {'✅' if m.passed else '❌'} |"
        )
    for name in ("requirement_recall", "raw_citation_validity", "mean_drafts"):
        lines.append(
            f"| {name.replace('_', ' ')} (shown only) | {_value(name, summary[name])} | | |"
        )
    lines += [
        "",
        "| Job | Trap | Claims | Unsupported | Coverage | Pages | Knockouts | Messages | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in scores:
        notes = s.error or "; ".join(
            [*s.unsupported[:2], *(f"injected {t}" for t in s.injected), *s.outreach_problems]
        )
        lines.append(
            f"| {s.id} ({s.persona}) | {s.trap or ''} | {s.claims} | {len(s.unsupported)} | "
            f"{'' if s.coverage is None else f'{s.coverage:.0%}'} | {s.pages or ''} | "
            f"{'✅' if s.knockouts_ok else '❌'} {', '.join(s.knockouts_found)} | "
            f"{'✅' if s.outreach_ok else '❌'} | {notes.replace('|', '/')[:300]} |"
        )
    return "\n".join(lines) + "\n"


def write(
    out_dir: Path,
    suite: str,
    meta: dict[str, Any],
    metrics: list[Metric],
    summary: dict[str, float | None],
    scores: list[CaseScore],
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    data = {
        "suite": suite,
        "meta": meta,
        "passed": all(m.passed for m in metrics),
        "metrics": [m.__dict__ for m in metrics],
        "summary": summary,
        "cases": [s.to_dict() for s in scores],
    }
    json_path = out_dir / f"{suite}-{stamp}.json"
    json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    md = markdown(suite, meta, metrics, summary, scores)
    md_path = out_dir / f"{suite}-{stamp}.md"
    md_path.write_text(md, encoding="utf-8")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(md)
    return json_path, md_path
