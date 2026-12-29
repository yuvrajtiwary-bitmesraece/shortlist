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


def test_a_question_never_takes_the_keyboard_to_an_answer() -> None:
    # The deal-breaker question put the keyboard on "Yes, continue": a space typed in
    # another box at that moment answered it (headless Chrome, 2026-12-29).
    run = (JS / "run.js").read_text(encoding="utf-8")
    question = run[run.index("function showQuestion(") : run.index("function showError(")]
    assert "document.activeElement === document.body" in question
    assert ".focus()" not in question and "box.focus(" in question
    # And nothing that is fading out takes the next question with it.
    assert "closing = false;" in run[run.index("function ask(") : run.index("function pageNow(")]


def test_every_request_takes_the_cookies_own_token() -> None:
    # Signing in again in another tab replaces the CSRF token of every open page: a
    # request with the page's own old one was refused, and "Approve" lost the edits.
    for name in ("app.js", "run.js", "push.js"):
        assert "csrftoken=([^;]+)" in (JS / name).read_text(encoding="utf-8"), name


def test_buttons_that_ask_first_do_on_every_page() -> None:
    # "Delete this key" is on a page with app.js alone, and it deleted at once.
    heard = [p.name for p in OURS if "button[data-confirm]" in p.read_text(encoding="utf-8")]
    assert heard == ["app.js"]
    base = (JS.parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    assert "js/app.js" in base


def test_no_request_waits_for_ever() -> None:
    # HTMX waits without end by default, so its timeout message could never show, and one
    # poll without an answer stopped the polling for good.
    templates = JS.parents[1] / "templates"
    assert '"timeout":120000' in (templates / "base.html").read_text(encoding="utf-8")
    limit = '{"timeout": 10000}'
    assert limit in (templates / "runs" / "_events.html").read_text(encoding="utf-8")
    run = (JS / "run.js").read_text(encoding="utf-8")
    assert limit in run and "await token(controller.signal)" in run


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
