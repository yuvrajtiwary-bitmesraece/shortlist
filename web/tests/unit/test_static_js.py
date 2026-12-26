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


def test_a_refused_click_puts_the_job_page_back() -> None:
    # A busy AI service (429) or a dropped connection used to take the reader's edits,
    # the finished report or the question with it. Checked in headless Chrome for both,
    # on Approve, Check again and the deal-breaker question (2026-12-25).
    run = (JS / "run.js").read_text(encoding="utf-8")
    click = run[run.index("state.before = pageNow();") :]
    # The page is kept before anything on it is cleared...
    for cleared in (
        "timeline.replaceChildren()",
        "closeReview();",
        "questionBox.replaceChildren()",
    ):
        assert cleared in click
    # ...and put back, not loaded again without the edits, when the click is refused.
    refused = run[run.index("if (error instanceof RunError && error.status) {") :]
    assert refused.index("putBack(error.message") < refused.index("startPolling()")


def test_each_copy_button_has_one_listener() -> None:
    # Two scripts answered "copy-link" on the job page: the second one put the page's own
    # address on the clipboard, over the resume's share link.
    heard = [
        action
        for path in OURS
        for action in re.findall(r'data-action="(copy[\w-]*)"', path.read_text(encoding="utf-8"))
    ]
    assert sorted(heard) == sorted(set(heard)) and len(heard) >= 2, heard


def test_a_form_that_needs_the_ai_wakes_it_at_the_first_touch() -> None:
    # A sleeping AI service took 4 s to load what it needs (measured 2026-12-26), and a
    # new user's resume and first job both paid that after pressing the button.
    app = (JS / "app.js").read_text(encoding="utf-8")
    assert 'fetch(url + "/health?warm=1").catch(() => {});' in app
    templates = JS.parents[1] / "templates"
    for name in ("profiles/_upload_form.html", "jobs/_new_form.html", "outreach/_answers.html"):
        form = (templates / name).read_text(encoding="utf-8")
        assert 'data-wakes-ai="{{ wake_ai_url }}"' in form, name
