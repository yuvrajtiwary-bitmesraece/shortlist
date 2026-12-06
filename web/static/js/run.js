// Live run progress on the job page (spec 3.6, 3.16).
//
// The browser gets a 10-minute token from /ai/token, then reads the AI service's
// Server-Sent Events with fetch() and a stream reader (EventSource can't send an
// Authorization header). If the stream breaks while a run exists, the page falls back
// to HTMX polling of /runs/<id>/events every 1.5 s, which reads run_events from the
// database. Text from the server is only ever set with textContent.
(() => {
  "use strict";
  const root = document.getElementById("run");
  if (!root) return;

  const timeline = document.getElementById("timeline");
  const questionBox = document.getElementById("question");
  const errorBox = document.getElementById("run-error");
  const startButton = root.querySelector('[data-action="start"]');
  const retryButton = root.querySelector('[data-action="retry"]');
  const PLACEHOLDER_ID = "00000000-0000-0000-0000-000000000000";

  const state = {
    runId: root.dataset.runId || null,
    lastSeq: Number(root.dataset.lastSeq || 0),
    token: null,
    tokenExpires: 0,
    busy: false,
  };

  class RunError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.status = status;
    }
  }

  function csrfToken() {
    try {
      return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRFToken"] || "";
    } catch {
      return "";
    }
  }

  async function token() {
    if (state.token && Date.now() < state.tokenExpires - 30_000) return state.token;
    const response = await fetch(root.dataset.tokenUrl, {
      method: "POST",
      headers: { "X-CSRFToken": csrfToken() },
      credentials: "same-origin",
    });
    if (!response.ok) throw new RunError("Your session has ended. Reload the page and sign in again.");
    const body = await response.json();
    state.token = body.token;
    state.tokenExpires = Date.now() + body.expires_in * 1000;
    return state.token;
  }

  function addEvent(seq, type, message) {
    if (seq && seq <= state.lastSeq) return; // already on the page
    if (seq) state.lastSeq = seq;
    if (!message) return;
    const item = document.createElement("li");
    item.className = "timeline-" + type;
    if (seq) item.dataset.seq = String(seq);
    item.textContent = message;
    timeline.hidden = false;
    timeline.appendChild(item);
  }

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

  function showQuestion(payload) {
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
    questionBox.replaceChildren(box);
    row.querySelector("button").focus();
  }

  function showError(message) {
    errorBox.textContent = message;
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
    if (window.htmx) window.htmx.ajax("GET", root.dataset.fitUrl, { target: "#fit", swap: "innerHTML" });
  }

  function stopped(status) {
    stopPolling();
    state.busy = false;
    root.dataset.runStatus = status;
    if (status === "awaiting_input") {
      startButton.hidden = true;
      return;
    }
    startButton.hidden = false;
    startButton.textContent = "Check again";
    retryButton.hidden = status !== "failed";
    loadFit();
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
    if (event === "run") {
      state.runId = data.run_id;
      root.dataset.runId = data.run_id;
    } else if (event === "awaiting_input") {
      addEvent(id, event, data.message);
      showQuestion(data.data || {});
    } else if (event === "end") {
      stopped(data.status);
    } else {
      addEvent(id, event, data.message);
    }
  }

  async function stream(path, body) {
    clearError();
    setBusy(true);
    let ended = false;
    try {
      const response = await fetch(root.dataset.aiUrl + path, {
        method: "POST",
        headers: {
          Authorization: "Bearer " + (await token()),
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(body),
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
      if (error instanceof RunError && error.status) {
        // The AI service said no before anything started.
        setBusy(false);
        retryButton.hidden = root.dataset.runStatus !== "failed";
        showError(error.message);
      } else if (state.runId) {
        startPolling(); // the run exists: follow it from the database
      } else {
        setBusy(false);
        showError(
          error instanceof RunError ? error.message : "We couldn't reach our AI service. Please try again.",
        );
      }
    }
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button || state.busy) return;
    const action = button.dataset.action;
    if (action === "start") {
      timeline.replaceChildren();
      timeline.hidden = true;
      questionBox.replaceChildren();
      document.getElementById("fit").replaceChildren();
      state.runId = null;
      state.lastSeq = 0;
      stream("/v1/runs", { job_id: root.dataset.jobId });
    } else if (action === "decide" && state.runId) {
      questionBox.replaceChildren();
      stream(`/v1/runs/${state.runId}/resume`, { decision: button.dataset.decision });
    } else if (action === "retry" && state.runId) {
      stream(`/v1/runs/${state.runId}/resume`, {});
    }
  });

  // Polling responses say when the run stops (HX-Trigger: run-stopped).
  document.body.addEventListener("run-stopped", (event) => {
    syncSeq();
    stopped((event.detail && event.detail.status) || "completed");
  });

  // A run still going (another tab, or a reload): follow it.
  if (["queued", "running"].includes(root.dataset.runStatus)) {
    state.busy = true;
    startPolling();
  }
})();
