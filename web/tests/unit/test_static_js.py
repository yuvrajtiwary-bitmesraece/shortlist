# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Rules our own JavaScript has to keep, checked without a browser."""

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "static" / "js"
OURS = sorted(p for p in JS.glob("*.js") if not p.name.endswith(".min.js"))


def test_every_htmx_ajax_call_names_its_source() -> None:
    # htmx queues requests per source element and keeps only the newest waiting one.
    # A call with no source shares <body> with every other such call, so a burst of
    # them (a run ending refreshes 7 parts of the job page) loses all but one or two.
    calls = 0
    for path in OURS:
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"htmx\.ajax\(", text):
            calls += 1
            line = text.count("\n", 0, match.start()) + 1
            call = text[match.end() : text.index(";", match.end())]
            assert "source:" in call, f"{path.name}:{line} calls htmx.ajax without a source"
    assert calls, "no htmx.ajax calls found: did the scripts move?"


def test_the_run_stream_is_dropped_when_it_goes_quiet() -> None:
    # A phone that changed networks keeps a dead connection open: without a limit the
    # page sat on "running" until a reload. The AI service sends a keep-alive every
    # 10 s, so 30 s of silence ends the stream and the page polls the database instead
    # (checked in headless Chrome with a stream that goes silent, 2026-12-13).
    run = (JS / "run.js").read_text(encoding="utf-8")
    assert "const STREAM_QUIET_MS = 30_000;" in run
    assert "signal: controller.signal" in run
    # Polling waits while offline and picks up again when the connection comes back.
    assert "!navigator.onLine" in run and 'addEventListener("online", comeBack)' in run
