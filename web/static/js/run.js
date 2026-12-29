// SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Live run progress on the job page (spec 3.6, 3.16).
//
// The browser gets a 10-minute token from /ai/token, then reads the AI service's
// Server-Sent Events with fetch() and a stream reader (EventSource can't send an
// Authorization header). If the stream breaks while a run exists, the page falls back
// to HTMX polling of /runs/<id>/events every 1.5 s, which reads run_events from the
// database. Text from the server is only ever set with textContent.
//
// When the run pauses for the resume review, the review screen is an HTMX partial
// (/runs/<id>/review); Approve sends the choices back to the AI service.
//
// Every event lands in #timeline (folded away as "every step, word for word"); the
// stepper above it is drawn from those events alone, so the stream, the polling
// fallback and a reload all show the same thing.
(() => {
  "use strict";

  // Copy buttons for the share link: the resume card's (copies its input) and the
  // "ready" strip's (copies data-copy). Either may be outside #run.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest('button[data-action="copy-link"]');
    if (!button) return;
    const input = button.dataset.target ? document.getElementById(button.dataset.target) : null;
    const value = button.dataset.copy || input?.value || "";
    const status = button.closest("section, .run-ready")?.querySelector("[data-copy-status]");
    const label = button.querySelector("[data-copy-label]");
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      if (status) status.textContent = "Copied.";
      if (label) {
        label.textContent = "Copied";
        window.setTimeout(() => (label.textContent = "Copy link"), 1800);
      }
    } catch {
      // No clipboard (an old browser, or permission refused).
      if (input) input.select();
      if (status) status.textContent = input ? "Press Ctrl+C to copy." : "Copy it from the card below.";
      if (label) label.textContent = "Copy it below";
    }
  });

  const root = document.getElementById("run");
  if (!root) return;

  const timeline = document.getElementById("timeline");
  const runLog = document.getElementById("run-log");
  const stepsBox = document.getElementById("run-steps");
  const questionBox = document.getElementById("question");
  const errorBox = document.getElementById("run-error");
  const startButton = root.querySelector('[data-action="start"]');
  const retryButton = root.querySelector('[data-action="retry"]');
  const PLACEHOLDER_ID = "00000000-0000-0000-0000-000000000000";

  const readyBox = document.getElementById("run-ready");

  const state = {
    runId: root.dataset.runId || null,
    lastSeq: Number(root.dataset.lastSeq || 0),
    token: null,
    tokenExpires: 0,
    busy: false,
    // A run started or resumed on this page: the page follows it (to the review, back
    // to the stages after Approve, to the result at the end). A run found on load isn't.
    following: false,
    // Polling gave up (offline, say): it starts again when the connection is back.
    lost: false,
    // The page before a click the AI service hasn't answered yet (pageNow), else null.
    before: null,
  };
  const MAX_EDIT_CHARS = 1000;
  // The AI service sends a keep-alive every 10 s (runner.HEARTBEAT_S): this long with
  // nothing at all means the stream is dead (a phone that changed networks keeps a
  // dead connection open), so the page follows the run from the database instead.
  const STREAM_QUIET_MS = 30_000;

  const pause = (ms) => new Promise((done) => window.setTimeout(done, ms));

  // --- Moving the page with the run ------------------------------------------
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");

  // Bring `el` to the top of the screen (under the sticky header: its scroll-margin).
  function reveal(el) {
    if (!el) return;
    el.scrollIntoView({ behavior: calm.matches ? "auto" : "smooth", block: "start" });
  }

  // Calls `done` once the page has stopped gliding (or at once if it isn't moving).
  function afterScroll(done) {
    let called = false;
    let timer = 0;
    const finish = () => {
      if (called) return;
      called = true;
      window.clearTimeout(timer);
      window.removeEventListener("scrollend", finish);
      done();
    };
    window.addEventListener("scrollend", finish);
    timer = window.setTimeout(finish, 900); // no scrollend (Safari) or nothing to scroll
  }

  let closing = false;

  // After Approve: the review fades, the page glides up to the stages, and only then is
  // the review taken away, its space closing smoothly. Taking a long review away at once
  // shortened the page under the reader and dropped them at the bottom (2026-12-09).
  function closeReview() {
    const shown = [...questionBox.children];
    for (const field of questionBox.querySelectorAll("button, input, textarea")) field.disabled = true;
    if (!shown.length || calm.matches) {
      reveal(stepsBox);
      questionBox.replaceChildren();
      return;
    }
    questionBox.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 220, easing: "ease-out", fill: "forwards" });
    reveal(stepsBox);
    closing = true;
    afterScroll(() => {
      // A refused Approve has put the review back (pageNow), or the next question is here
      // already (an edit to confirm comes in half a second): leave it alone.
      if (!closing) return;
      closing = false;
      const height = questionBox.offsetHeight;
      questionBox.replaceChildren();
      for (const animation of questionBox.getAnimations()) animation.cancel();
      questionBox.animate([{ height: height + "px" }, { height: "0px" }], {
        duration: 360,
        easing: "cubic-bezier(0.16, 1, 0.3, 1)",
      });
    });
  }

  // The next question, over whatever is still fading out. Its clean-up used to take a
  // quick one away too, and left "Waiting for you" with nothing to press (2026-12-29).
  function ask(node) {
    closing = false;
    for (const animation of questionBox.getAnimations()) animation.cancel();
    questionBox.replaceChildren(node);
  }

  // The page as it is before a click that asks the AI service for something. If the answer
  // is no (busy, no free runs left) or nothing gets through, restore() puts all of it
  // back: the finished report, the question, and the review with the reader's own edits in
  // it. The same nodes go back, so nothing typed is lost (2026-12-25).
  function pageNow() {
    const kept = [timeline, questionBox, readyBox, document.getElementById("fit")]
      .filter(Boolean)
      .map((box) => [box, [...box.childNodes]]);
    const buttons = [startButton, retryButton].map((button) => [button, button.hidden]);
    const { runId, lastSeq } = state;
    const status = root.dataset.runStatus || "";
    const open = stepsBox?.dataset.open;
    const scrolled = window.scrollY;
    const restore = () => {
      closing = false;
      for (const animation of questionBox.getAnimations()) animation.cancel();
      for (const [box, nodes] of kept) box.replaceChildren(...nodes);
      for (const field of questionBox.querySelectorAll("button, input, textarea")) field.disabled = false;
      state.runId = runId;
      state.lastSeq = lastSeq;
      root.dataset.runStatus = status;
      if (stepsBox && open) stepsBox.dataset.open = open;
      state.busy = false;
      state.following = false;
      for (const [button, hidden] of buttons) button.hidden = hidden;
      renderSteps();
      window.scrollTo({ top: scrolled, behavior: "instant" });
    };
    return { runId, status, lastSeq, restore };
  }

  // The service said no, or never heard: back to how it was, and say why.
  function putBack(message, offerKey = false) {
    state.before?.restore();
    state.before = null;
    showError(message, offerKey);
    const box = errorBox.getBoundingClientRect();
    if (box.top < 0 || box.bottom > window.innerHeight) errorBox.scrollIntoView({ block: "center" });
  }

  // The review arrived (HTMX swap into #question, or with the polling fallback): show it
  // whole, and bring it into view if the reader is following the run and it opened below
  // the screen.
  const arrived = (event) => {
    if (event.detail.target !== questionBox || !questionBox.children.length) return;
    closing = false;
    for (const animation of questionBox.getAnimations()) animation.cancel();
    const top = questionBox.getBoundingClientRect().top;
    if (state.following && top > window.innerHeight * 0.6) reveal(questionBox);
  };
  document.body.addEventListener("htmx:afterSwap", arrived);
  document.body.addEventListener("htmx:oobAfterSwap", arrived);

  class RunError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.status = status;
    }
  }

  function csrfToken() {
    // The cookie's own token first: signing in again in another tab replaces the page's.
    const cookie = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1];
    if (cookie) return cookie;
    try {
      return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || "";
    } catch {
      return "";
    }
  }

  async function token(signal) {
    if (state.token && Date.now() < state.tokenExpires - 30_000) return state.token;
    const response = await fetch(root.dataset.tokenUrl, {
      method: "POST",
      headers: { "X-CSRFToken": csrfToken() },
      credentials: "same-origin",
      signal,
    });
    if (!response.ok) {
      // The demo (403) explains itself; anything else means the session ended.
      let message = "Your session has ended. Reload the page and sign in again.";
      if (response.status === 403) {
        try {
          message = (await response.json()).error || message;
        } catch {}
      }
      // With a status, the caller shows this instead of falling back to polling.
      throw new RunError(message, response.status);
    }
    const body = await response.json();
    state.token = body.token;
    state.tokenExpires = Date.now() + body.expires_in * 1000;
    return state.token;
  }

  function addEvent(seq, type, message, step = "") {
    if (seq && seq <= state.lastSeq) return; // already on the page
    if (seq) state.lastSeq = seq;
    if (!message) return;
    const item = document.createElement("li");
    item.className = "timeline-" + type;
    if (seq) item.dataset.seq = String(seq);
    item.dataset.type = type;
    item.dataset.step = step || "";
    item.textContent = message;
    timeline.appendChild(item);
  }

  // --- The stepper -------------------------------------------------------------
  // The graph's nodes, grouped into the stages a person cares about.
  const STAGES = [
    { title: "Read the job", steps: ["load_context", "parse_job"] },
    { title: "Match your evidence", steps: ["retrieve_evidence", "fit_check"] },
    { title: "Check for deal-breakers", steps: ["knockout_gate"], quiet: "No deal-breakers." },
    { title: "Tailor your resume", steps: ["draft_resume", "verify_claims", "critic"] },
    { title: "Your review", steps: ["prepare_review", "human_review"] },
    { title: "Make the one-page PDF", steps: ["render_pdf"] },
    { title: "Write your messages", steps: ["draft_outreach", "finalize"] },
  ];
  const SVG = "http://www.w3.org/2000/svg";

  function icon(className, path) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.6");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("class", className);
    const line = document.createElementNS(SVG, "path");
    line.setAttribute("d", path);
    line.setAttribute("pathLength", "24");
    svg.appendChild(line);
    return svg;
  }

  function sift(extra = "") {
    const box = document.createElement("span");
    box.className = ("sift " + extra).trim();
    box.setAttribute("aria-hidden", "true");
    box.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
    return box;
  }

  const stepper = (() => {
    if (!stepsBox) return null;
    const status = document.createElement("div");
    status.className = "run-status";
    const statusText = document.createElement("p");
    statusText.className = "run-status-text";
    const statusLabel = document.createElement("span");
    const doneMark = document.createElement("span");
    doneMark.className = "logo-tile size-5 rounded-full p-1";
    doneMark.setAttribute("aria-hidden", "true");
    doneMark.appendChild(icon("", "M5 12.5l4.5 4.5L19 7.5"));
    statusText.append(sift("text-violet-300"), doneMark, statusLabel);
    const count = document.createElement("span");
    count.className = "text-xs text-ink-400 tabular-nums";
    // A finished run folds its stages away (the results matter now); this opens them.
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "text-xs font-medium text-violet-300 hover:text-violet-200";
    toggle.hidden = true;
    toggle.addEventListener("click", () => {
      stepsBox.dataset.open = stepsBox.dataset.open === "yes" ? "no" : "yes";
      renderSteps();
    });
    status.append(statusText, count, toggle);
    const bar = document.createElement("div");
    bar.className = "run-progress";
    const fill = document.createElement("span");
    bar.appendChild(fill);
    const list = document.createElement("ol");
    list.className = "stepper";
    const rows = STAGES.map((stage) => {
      const item = document.createElement("li");
      item.className = "step";
      item.dataset.state = "pending";
      const node = document.createElement("span");
      node.className = "step-node";
      node.setAttribute("aria-hidden", "true");
      const dot = document.createElement("span");
      dot.className = "dot";
      const wait = document.createElement("span");
      wait.className = "icon-wait";
      node.append(dot, sift(), icon("icon-check", "M5 12.5l4.5 4.5L19 7.5"), wait,
        icon("icon-x", "M7 7l10 10M17 7L7 17"));
      const body = document.createElement("div");
      body.className = "min-w-0";
      const title = document.createElement("p");
      title.className = "step-title";
      title.textContent = stage.title;
      const state = document.createElement("span");
      state.className = "sr-only";
      title.appendChild(state);
      body.appendChild(title);
      item.append(node, body);
      list.appendChild(item);
      return { item, body, state, detail: null, warn: null };
    });
    stepsBox.append(status, bar, list);
    return { status, statusText, statusLabel, doneMark, count, toggle, list, fill, rows };
  })();

  const SPOKEN = {
    pending: "not started", active: "in progress", done: "done",
    waiting: "waiting for you", error: "stopped", skipped: "skipped",
  };

  // One line under a stage; replaced (so it eases in) only when its text changes.
  function setLine(row, key, text, tone) {
    const current = row[key];
    if ((current?.textContent || "") === text && (current?.dataset.tone || "") === tone) return;
    if (current) current.remove();
    row[key] = null;
    if (!text) return;
    const line = document.createElement("p");
    line.className = "step-detail";
    if (tone) line.dataset.tone = tone;
    line.textContent = text;
    row.body.appendChild(line);
    row[key] = line;
  }

  function stages() {
    const found = STAGES.map(() => ({ state: "pending", detail: "", warn: "", tone: "" }));
    let reached = -1;
    let end = null;
    for (const item of timeline.children) {
      const type = item.dataset.type || "";
      const text = item.textContent.trim();
      if (type === "completed" || type === "error") {
        end = { type, text };
        continue;
      }
      const at = STAGES.findIndex((stage) => stage.steps.includes(item.dataset.step || ""));
      if (at < 0) continue;
      end = null; // the run went on after that (a retry)
      if (at > reached) {
        for (let k = 0; k < at; k += 1) {
          if (found[k].state === "done") continue;
          found[k].state = "done";
          found[k].tone = "";
          if (!found[k].detail && STAGES[k].quiet) found[k].detail = STAGES[k].quiet;
        }
        reached = at;
      }
      const stage = found[at];
      stage.state = type === "awaiting_input" ? "waiting" : "active";
      if (type === "warning") stage.warn = text;
      else if (text) stage.detail = text;
    }
    return { found, reached, end };
  }

  function renderSteps() {
    if (!stepper) return;
    const status = root.dataset.runStatus || "";
    const live = status === "running" || status === "queued";
    const { found, end, reached: furthest } = stages();
    let reached = furthest;
    if (!timeline.children.length && !live) {
      stepsBox.hidden = true;
      if (runLog) runLog.hidden = true;
      return;
    }
    stepsBox.hidden = false;
    if (runLog) runLog.hidden = !timeline.children.length;
    if (reached < 0) {
      reached = 0;
      found[0].state = live ? "active" : "pending";
      if (live && !found[0].detail) found[0].detail = "Starting…";
    }
    // "cancelled" with an ending of its own is the reader's "No, stop here"; without one,
    // the run was closed because nobody answered (#run-error says so).
    const closed = status === "cancelled" && !end;
    const failed = status === "failed" || end?.type === "error" || closed;
    const finished = !failed && (status === "completed" || end?.type === "completed");
    if (failed) {
      found[reached].state = "error";
      const why = end?.text || found[reached].detail || "This step stopped.";
      found[reached].detail = closed ? "It stopped here." : why;
      found[reached].tone = "error";
    } else if (finished) {
      found.forEach((stage, k) => {
        if (k <= reached) stage.state = "done";
        else stage.state = "skipped";
      });
    } else if (!live && found[reached].state === "active" && status !== "awaiting_input") {
      found[reached].state = "pending"; // nothing is running: don't spin
    }

    let done = 0;
    stepper.rows.forEach((row, k) => {
      const stage = found[k];
      if (stage.state === "done") done += 1;
      if (row.item.dataset.state !== stage.state) row.item.dataset.state = stage.state;
      row.state.textContent = ", " + SPOKEN[stage.state];
      if (stage.state === "active") row.item.setAttribute("aria-current", "step");
      else row.item.removeAttribute("aria-current");
      setLine(row, "detail", stage.state === "skipped" ? "" : stage.detail, stage.tone);
      setLine(row, "warn", stage.warn, "warn");
    });

    const waiting = found.some((stage) => stage.state === "waiting");
    let label = "Working on it";
    if (failed) label = "Stopped";
    else if (finished) label = end?.text || "Done";
    else if (waiting) label = "Waiting for you";
    else if (!live) label = "Paused";
    stepper.statusLabel.textContent = label;
    stepper.statusText.querySelector(".sift").hidden = !live || waiting;
    stepper.doneMark.hidden = !finished;
    stepper.count.textContent = finished ? "" : `${Math.min(done + 1, STAGES.length)} of ${STAGES.length}`;
    const open = !finished || stepsBox.dataset.open === "yes";
    stepper.list.hidden = !open;
    if (runLog) runLog.hidden = !timeline.children.length || !open;
    stepper.toggle.hidden = !finished;
    stepper.toggle.textContent = open ? "Hide the steps" : "Show the steps";
    stepper.toggle.setAttribute("aria-expanded", String(open));
    stepper.fill.style.transform = `scaleX(${finished ? 1 : done / STAGES.length})`;
  }

  let drawQueued = false;
  function scheduleSteps() {
    if (drawQueued) return;
    drawQueued = true;
    window.requestAnimationFrame(() => {
      drawQueued = false;
      renderSteps();
    });
  }
  // Polling adds events with an out-of-band swap; redraw whenever the list changes.
  new MutationObserver(scheduleSteps).observe(timeline, { childList: true });

  function syncSeq() {
    for (const item of timeline.querySelectorAll("li[data-seq]")) {
      state.lastSeq = Math.max(state.lastSeq, Number(item.dataset.seq));
    }
  }

  function decisionButton(label, decision, className) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.dataset.action = "decide";
    button.dataset.decision = decision;
    button.textContent = label;
    return button;
  }

  // Every part loads as its own request. htmx queues requests per source element and
  // keeps only the newest waiting one; with no source they'd all share <body>, so when
  // a run ended, the resume, messages and people cards were dropped until a reload.
  function load(url, selector) {
    const target = document.querySelector(selector);
    if (!window.htmx || !url || !target) return Promise.resolve();
    return window.htmx.ajax("GET", url, { source: target, target, swap: "innerHTML" });
  }

  // A part that loads itself, so if it can't, app.js offers "Try again" in its place.
  function loadReview() {
    if (!state.runId || !window.htmx) return;
    const part = document.createElement("div");
    part.className = "text-sm text-ink-400";
    part.textContent = "Opening your review…";
    part.setAttribute("hx-get", root.dataset.reviewUrl.replace(PLACEHOLDER_ID, state.runId));
    part.setAttribute("hx-trigger", "load");
    part.setAttribute("hx-target", "#question");
    part.setAttribute("hx-swap", "innerHTML");
    ask(part);
    window.htmx.process(part);
  }

  function reviewAnswer() {
    const form = document.getElementById("review-form");
    const decisions = {};
    if (!form) return { decisions, confirm_unproven: false };
    for (const item of form.querySelectorAll("[data-bullet-id]")) {
      const checked = item.querySelector('input[type="radio"]:checked');
      const action = checked ? checked.value : "keep";
      if (action === "keep") continue;
      const decision = { action };
      if (action === "edit") {
        const text = (item.querySelector("textarea")?.value || "").trim();
        if (!text) continue; // nothing typed: the line stays as it is
        decision.text = text.slice(0, MAX_EDIT_CHARS);
      }
      decisions[item.dataset.bulletId] = decision;
    }
    const confirm = form.querySelector('input[name="confirm_unproven"]');
    return { decisions, confirm_unproven: Boolean(confirm && confirm.checked) };
  }

  function refreshResume() {
    load(root.dataset.resumeUrl, "#resume");
    load(root.dataset.messagesUrl, "#messages");
    refreshCards();
  }

  // The people, HR email and tracker cards use the job's company and the approved
  // resume: after a run, or the job's first read (HX-Trigger job-changed), they're
  // drawn again so nothing on the page is from before. data-cards: "url #target|…".
  function refreshCards() {
    for (const pair of (root.dataset.cards || "").split("|")) {
      const [url, target] = pair.split(" ");
      if (target) load(url, target);
    }
  }
  document.body.addEventListener("job-changed", refreshCards);
  // The share link was revoked: nothing on the page may offer it any more.
  document.body.addEventListener("share-revoked", () => {
    load(root.dataset.messagesUrl, "#messages");
    if (readyBox?.children.length) loadReady();
    refreshCards();
  });

  function showQuestion(payload) {
    if (payload.kind === "review") {
      loadReview();
      return;
    }
    const box = document.createElement("div");
    box.className = "alert-warning";
    box.setAttribute("role", "group");
    const text = document.createElement("p");
    text.className = "font-medium";
    text.textContent = payload.question || "Continue?";
    box.appendChild(text);
    if (Array.isArray(payload.knockouts) && payload.knockouts.length) {
      const list = document.createElement("ul");
      list.className = "mt-1 list-disc pl-5";
      for (const knockout of payload.knockouts) {
        const item = document.createElement("li");
        item.textContent = knockout.detail;
        list.appendChild(item);
      }
      box.appendChild(list);
    }
    const row = document.createElement("div");
    row.className = "mt-3 flex flex-wrap gap-2";
    row.append(
      decisionButton("Yes, continue", "yes", "btn btn-primary"),
      decisionButton("No, stop here", "no", "btn btn-secondary"),
    );
    box.appendChild(row);
    ask(box);
    // The keyboard goes to the question only if it isn't in use, and never to "Yes": a
    // space typed in another box answered it (2026-12-29).
    if (document.activeElement === document.body) {
      box.tabIndex = -1;
      box.focus({ preventScroll: true });
    }
  }

  function showError(message, offerKey = false) {
    errorBox.textContent = message;
    if (offerKey && root.dataset.keyUrl) {
      // No free runs left, today's budget used up, or a saved key that stopped working.
      const link = document.createElement("a");
      link.href = root.dataset.keyUrl;
      link.className = "link ml-1";
      link.textContent = "Add your free Gemini key →";
      errorBox.append(" ", link);
    }
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.hidden = true;
    errorBox.textContent = "";
  }

  function setBusy(busy) {
    state.busy = busy;
    startButton.hidden = busy;
    if (busy) retryButton.hidden = true;
  }

  function loadFit() {
    return load(root.dataset.fitUrl, "#fit");
  }

  function loadReady() {
    return load(root.dataset.readyUrl, "#run-ready");
  }

  function stopped(status) {
    stopPolling();
    document.dispatchEvent(new Event("shortlist:changed"));
    state.busy = false;
    root.dataset.runStatus = status;
    scheduleSteps();
    if (status === "awaiting_input") {
      startButton.hidden = true;
      return;
    }
    startButton.hidden = false;
    startButton.textContent = "Check again";
    retryButton.hidden = status !== "failed";
    const shown = [loadFit()];
    if (status === "completed") {
      refreshResume();
      shown.push(loadReady());
    }
    // The reader watched it happen: end on the result (the stages fold to one line,
    // then "Your application is ready", then the fit), once it's on the page.
    if (state.following && status === "completed") {
      Promise.allSettled(shown).then(() => window.requestAnimationFrame(() => reveal(stepsBox)));
    }
    state.following = false;
  }

  function startPolling() {
    const current = document.getElementById("poller");
    if (!state.runId || !current || current.hasAttribute("hx-get") || !window.htmx) return;
    const poller = document.createElement("div");
    poller.id = "poller";
    const url = root.dataset.eventsUrl.replace(PLACEHOLDER_ID, state.runId);
    poller.setAttribute("hx-get", url + "?after=" + state.lastSeq);
    poller.setAttribute("hx-trigger", "load, every 1500ms");
    poller.setAttribute("hx-swap", "none");
    poller.setAttribute("hx-request", '{"timeout": 10000}'); // as in runs/_events.html
    current.replaceWith(poller);
    window.htmx.process(poller);
  }

  function stopPolling() {
    const current = document.getElementById("poller");
    if (current && current.hasAttribute("hx-get")) {
      const empty = document.createElement("div");
      empty.id = "poller";
      current.replaceWith(empty);
    }
  }

  function parseBlock(block) {
    let event = "message";
    let data = "";
    let id = 0;
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue; // comments are heartbeats
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") data += (data ? "\n" : "") + value;
      else if (field === "id") id = Number(value) || 0;
    }
    return { event, data: data ? JSON.parse(data) : {}, id };
  }

  function handle({ event, data, id }) {
    state.before = null; // accepted: the page goes on from here
    if (event === "run") {
      state.runId = data.run_id;
      root.dataset.runId = data.run_id;
    } else if (event === "awaiting_input") {
      root.dataset.runStatus = "awaiting_input";
      addEvent(id, event, data.message, data.step);
      showQuestion(data.data || {});
    } else if (event === "end") {
      stopped(data.status);
    } else {
      addEvent(id, event, data.message, data.step);
    }
  }

  // "Check my fit" began a run this page never heard of (the answer was lost, or another
  // tab began it): the job's own page knows. True if there is one, and it's followed.
  async function findRun() {
    try {
      const response = await fetch(window.location.pathname, {
        credentials: "same-origin",
        signal: AbortSignal.timeout(10_000),
      });
      if (!response.ok || response.redirected) return false;
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const { runId, runStatus } = page.getElementById("run")?.dataset || {};
      const going = ["queued", "running"].includes(runStatus);
      if (!runId || (runId === state.before?.runId && !going)) return false;
      state.before = null;
      state.runId = runId;
      state.lastSeq = 0;
      root.dataset.runId = runId;
      startPolling();
      return true;
    } catch {
      return false;
    }
  }

  async function stream(path, body) {
    document.dispatchEvent(new Event("shortlist:changed"));
    clearError();
    setBusy(true);
    root.dataset.runStatus = "running";
    scheduleSteps();
    let sent = false;
    let ended = false;
    const controller = new AbortController();
    let quietTimer = 0;
    const heard = () => {
      window.clearTimeout(quietTimer);
      quietTimer = window.setTimeout(() => controller.abort(), STREAM_QUIET_MS);
    };
    try {
      if (!navigator.onLine) throw new TypeError("offline");
      heard();
      const authorization = "Bearer " + (await token(controller.signal));
      heard();
      sent = true;
      const response = await fetch(root.dataset.aiUrl + path, {
        method: "POST",
        headers: {
          Authorization: authorization,
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!response.ok) {
        let message = "Something went wrong. Please try again.";
        try {
          const detail = (await response.json()).detail;
          if (typeof detail === "string") message = detail;
        } catch {
          // not JSON: keep the generic message
        }
        throw new RunError(message, response.status);
      }
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        heard();
        buffer += value.replace(/\r\n?/g, "\n");
        let cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const message = parseBlock(buffer.slice(0, cut));
          buffer = buffer.slice(cut + 2);
          if (message.event === "end") ended = true;
          handle(message);
        }
      }
      if (!ended) throw new RunError("The connection dropped.");
    } catch (error) {
      const conflict = error instanceof RunError && error.status === 409;
      if (conflict && state.runId) {
        // Finished or answered in another tab, or another check is going: the database
        // knows which, and if nothing moved the page goes back, with the reason.
        if (state.before) state.before.why = error.message;
        startPolling();
      } else if (conflict && (await findRun())) {
        // Another tab began it: this page follows it now.
      } else if (error instanceof RunError && error.status) {
        // The AI service said no before anything started.
        const refused = error.status === 403 || error.status === 429;
        putBack(error.message, refused && error.message.includes("Gemini key"));
      } else if (sent && state.runId) {
        // The run exists: follow it from the database. If it turns out this click never
        // arrived, the page goes back (htmx:oobBeforeSwap below).
        startPolling();
      } else if (sent && navigator.onLine && (await pause(1000), await findRun())) {
        // It had begun: only the answer was lost.
      } else if (navigator.onLine) {
        putBack("We couldn't reach our AI service. Please try again.");
      } else {
        putBack("You're offline, so nothing was sent. Try again when you're connected.");
      }
    } finally {
      window.clearTimeout(quietTimer);
    }
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button || state.busy) return;
    const action = button.dataset.action;
    if (!["start", "decide", "approve", "retry"].includes(action)) return;
    if (action !== "start" && !state.runId) return;
    state.before = pageNow();
    state.following = true;
    if (action === "start") {
      timeline.replaceChildren();
      if (stepsBox) delete stepsBox.dataset.open;
      questionBox.replaceChildren();
      readyBox?.replaceChildren();
      document.getElementById("fit").replaceChildren();
      state.runId = null;
      state.lastSeq = 0;
      stream("/v1/runs", { job_id: root.dataset.jobId });
    } else if (action === "decide") {
      questionBox.replaceChildren();
      stream(`/v1/runs/${state.runId}/resume`, { decision: button.dataset.decision });
    } else if (action === "approve") {
      const review = reviewAnswer();
      closeReview();
      stream(`/v1/runs/${state.runId}/resume`, { review });
    } else if (action === "retry") {
      stream(`/v1/runs/${state.runId}/resume`, {});
    }
  });

  // Polling responses say when the run stops (HX-Trigger: run-stopped). A run the
  // server closed because it stopped moving comes with its message.
  document.body.addEventListener("run-stopped", (event) => {
    syncSeq();
    const detail = event.detail || {};
    stopped(detail.status || "completed");
    if (detail.message) showError(detail.message);
  });

  // The connection broke while a click was on its way, so the page asked the database. If
  // the run is where it was, with nothing new, the click never arrived: the page goes back
  // to before it, instead of taking a fresh review without the reader's edits. (The status
  // comes in the response's HX-Trigger, before its swaps; new events come before #question.)
  document.body.addEventListener("htmx:oobBeforeSwap", (event) => {
    if (!state.before || event.detail.target !== questionBox) return;
    const status = root.dataset.runStatus;
    if (["queued", "running"].includes(status)) return; // moving, or not known yet
    syncSeq();
    if (status !== state.before.status || state.lastSeq > state.before.lastSeq) {
      state.before = null; // it did arrive, and the run went on
      return;
    }
    event.detail.shouldSwap = false;
    putBack(state.before.why || "That didn't reach us, so nothing has changed. Please try again.");
  });

  // The polling fallback costs a server call each time (delta 2026-12-09): none while
  // the tab is hidden or the device offline (the next tick after it's back catches up),
  // and it gives up after a few failures in a row instead of retrying forever, until
  // the connection or the tab comes back.
  const MAX_POLL_FAILURES = 5;
  let pollFailures = 0;
  const isPoller = (event) => event.detail?.elt?.id === "poller";
  document.body.addEventListener("htmx:beforeRequest", (event) => {
    if (isPoller(event) && (document.hidden || !navigator.onLine)) event.preventDefault();
  });
  document.body.addEventListener("htmx:afterRequest", (event) => {
    if (isPoller(event) && event.detail.successful) pollFailures = 0;
  });
  const pollFailed = (event) => {
    if (!isPoller(event)) return;
    pollFailures += 1;
    if (pollFailures < MAX_POLL_FAILURES) return;
    pollFailures = 0;
    stopPolling();
    state.busy = false;
    state.lost = true;
    showError(
      "We lost touch with this run. It carries on: this page catches up when you're back online or come back to this tab, or reload it.",
    );
  };
  document.body.addEventListener("htmx:responseError", pollFailed);
  document.body.addEventListener("htmx:sendError", pollFailed);
  document.body.addEventListener("htmx:timeout", pollFailed);
  const comeBack = () => {
    if (!state.lost || !state.runId || document.hidden || !navigator.onLine) return;
    state.lost = false;
    clearError();
    state.busy = true;
    syncSeq();
    startPolling(); // from the last event on the page: nothing is missed or shown twice
  };
  window.addEventListener("online", comeBack);
  document.addEventListener("visibilitychange", comeBack);

  // A run still going (another tab, or a reload): follow it.
  if (["queued", "running"].includes(root.dataset.runStatus)) {
    state.busy = true;
    startPolling();
  }
  renderSteps();

  // "Check my fit" is on screen: wake the AI service while the reader reads, so the
  // click doesn't also wait for it to start (a cold start is a second or two).
  if (startButton && !startButton.hidden && root.dataset.aiUrl) {
    const wake = () => fetch(root.dataset.aiUrl + "/health?warm=1").catch(() => {});
    if ("requestIdleCallback" in window) window.requestIdleCallback(wake, { timeout: 3000 });
    else window.setTimeout(wake, 1500);
  }
})();
