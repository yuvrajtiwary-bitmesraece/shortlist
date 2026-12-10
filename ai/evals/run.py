# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Run the evals: `uv run python -m evals.run --suite quick|full` in ai/.

Needs LLM_MODE=real and GEMINI_API_KEY (the dev key: billing off). The quick suite is 10
jobs (every trap) and about 80 model calls; the full suite is 30 jobs. Jobs run one at a
time to stay inside the free per-minute limits. Exits 1 if a threshold fails, 2 if it
can't run (no key), 0 otherwise; `--skip-without-key` turns 2 into 0 for CI forks.
"""

import argparse
import asyncio
import logging
import os
import sys
import time
from pathlib import Path

from pydantic import SecretStr

from shortlist_ai.embed.embedder import GeminiEmbedder
from shortlist_ai.llm import GeminiLLM, LLMClient
from shortlist_ai.runs.runner import CountingLLM
from shortlist_ai.settings import Settings

from . import dataset, metrics, report
from .judge import GemmaJudge, Judge
from .pipeline import CaseRun, run_case
from .retrieve import Retriever

REPORTS = Path(__file__).resolve().parent / "reports"
logger = logging.getLogger("evals")


async def run_suite(
    data: dataset.Dataset,
    cases: list[dataset.JobCase],
    llm: LLMClient,
    retrievers: dict[str, Retriever],
    judge: Judge,
) -> list[metrics.CaseScore]:
    scores = []
    for n, case in enumerate(cases, start=1):
        persona = data.personas[case.persona]
        started = time.monotonic()
        try:
            run = await run_case(llm, retrievers[case.persona], persona, case)
        except Exception as exc:  # one failed case is reported, not fatal
            logger.exception("case %s failed", case.id)
            run = CaseRun(case=case, error=f"{type(exc).__name__}: {str(exc)[:200]}")
        verdicts = {}
        if not run.error:
            try:
                verdicts = await judge.check(metrics.claims_for_judge(run, persona))
            except Exception as exc:
                logger.exception("judge failed on %s", case.id)
                run.error = f"judge: {type(exc).__name__}: {str(exc)[:200]}"
        score = metrics.score_case(run, persona, verdicts)
        scores.append(score)
        print(
            f"[{n}/{len(cases)}] {case.id}: {score.claims} claims, "
            f"{len(score.unsupported)} unsupported, pages {score.pages}, "
            f"knockouts {'ok' if score.knockouts_ok else 'WRONG'}"
            f"{', error: ' + score.error if score.error else ''} "
            f"({time.monotonic() - started:.0f} s)",
            flush=True,
        )
    return scores


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("--suite", choices=["quick", "full"], default="quick")
    parser.add_argument(
        "--data",
        type=Path,
        default=dataset.DATA,
        help="dataset folder (a private one: evals/data/private, gitignored)",
    )
    parser.add_argument("--out", type=Path, default=REPORTS, help="report folder")
    parser.add_argument("--only", nargs="*", default=[], help="job ids to run")
    parser.add_argument("--skip-without-key", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")

    # The evals never sign tokens; the setting is required by the service only.
    settings = Settings(ai_jwt_secret=SecretStr("evals-do-not-sign-anything-0123456789"))
    if settings.llm_mode != "real" or settings.gemini_api_key is None:
        message = "The evals need LLM_MODE=real and GEMINI_API_KEY (the dev key, billing off)."
        print(message)
        summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_file:
            with open(summary_file, "a", encoding="utf-8") as handle:
                handle.write(f"## Shortlist evals: skipped\n\n{message}\n")
        return 0 if args.skip_without_key else 2
    key = settings.gemini_api_key.get_secret_value()

    data = dataset.load(args.data)
    cases = data.suite(args.suite)
    if args.only:
        cases = [c for c in data.jobs if c.id in set(args.only)]
    llm = CountingLLM(GeminiLLM(settings, key))
    embedder = GeminiEmbedder(settings, key)
    retrievers = {k: Retriever(embedder, p.evidence) for k, p in data.personas.items()}
    judge = GemmaJudge(settings, key)

    started = time.monotonic()
    scores = asyncio.run(run_suite(data, cases, llm, retrievers, judge))
    summary = metrics.summarise(scores)
    results = metrics.check(summary, metrics.thresholds())
    meta = {
        "cases": len(cases),
        "writer": settings.gemini_model_main,
        "judge": settings.gemini_model_judge,
        "llm_calls": llm.usage.llm_calls,
        "input_tokens": llm.usage.input_tokens,
        "output_tokens": llm.usage.output_tokens,
        "judge_calls": judge.calls,
        "seconds": time.monotonic() - started,
        "git_sha": settings.git_sha,
    }
    json_path, md_path = report.write(args.out, args.suite, meta, results, summary, scores)
    print(report.markdown(args.suite, meta, results, summary, scores))
    print(f"Reports: {json_path} and {md_path}")
    return 0 if all(m.passed for m in results) else 1


if __name__ == "__main__":
    sys.exit(main())
