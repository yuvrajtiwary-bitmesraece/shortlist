// SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Every page: when an HTMX request fails, say so (delta 2026-12-08).
//
// HTMX doesn't draw a 4xx or 5xx reply, so without this a server error, a timeout or a
// lost connection leaves a button that stops spinning and nothing else. Form errors come
// back as 422, which base.html's htmx-config tells HTMX to draw like any other reply; this
// is only for the failures nothing else shows. Background polling (hx-trigger "every …")
// is left alone: it retries by itself. So is a part marked data-optional, which works
// as it is (the landing page's buttons). Text is only ever set with textContent.
(() => {
  "use strict";

  const SERVER = "Something went wrong on our side. Try again in a moment.";
  const OFFLINE = "Couldn't reach Shortlist. Check your connection and try again.";
  const SHOWN_MS = 15000;
  let timer = 0;

  function polling(element) {
    return Boolean(element?.closest?.('[hx-trigger*="every"]'));
  }

  function hide() {
    const box = document.getElementById("request-error");
    if (box) box.hidden = true;
  }

  // A part of the page that loads by itself (on load, or when its fold opens) and
  // failed: say so in its place, with a way to try again, so its spinner doesn't spin on.
  function loadsItself(element) {
    const trigger = element?.getAttribute?.("hx-trigger") || "";
    const asks = element.hasAttribute("hx-get") || element.hasAttribute("hx-post");
    return asks && /\b(load|toggle)\b/.test(trigger);
  }

  function showRetry(element) {
    const line = document.createElement("span"); // the part may itself be a <p>
    line.className = "load-failed";
    line.append("Couldn't load this part. ");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "link";
    button.dataset.action = "reload-part";
    button.textContent = "Try again";
    line.append(button);
    element.replaceChildren(line);
  }

  function show(event, text) {
    const element = event.detail?.elt;
    if (polling(element) || element?.hasAttribute?.("data-optional")) return;
    if (element && loadsItself(element)) showRetry(element);
    const box = document.getElementById("request-error");
    const line = box?.querySelector("[data-request-error-text]");
    if (!box || !line) return;
    line.textContent = text;
    box.hidden = false;
    window.clearTimeout(timer);
    timer = window.setTimeout(hide, SHOWN_MS);
  }

  document.addEventListener("htmx:responseError", (event) => show(event, SERVER));
  document.addEventListener("htmx:sendError", (event) => show(event, OFFLINE));
  document.addEventListener("htmx:timeout", (event) => show(event, OFFLINE));
  document.addEventListener("click", (event) => {
    if (event.target.closest('[data-action="dismiss-request-error"]')) hide();
    const retry = event.target.closest('[data-action="reload-part"]');
    const part = retry?.closest("[hx-get], [hx-post]");
    if (part && window.htmx) {
      hide();
      retry.disabled = true;
      const post = part.hasAttribute("hx-post");
      const url = part.getAttribute(post ? "hx-post" : "hx-get");
      window.htmx.ajax(post ? "POST" : "GET", url, { source: part });
    }
  });

  // HTMX buttons and forms wait while their request runs, so a second click can't send
  // it twice (a page of the people card, Undo, Revoke, EarlyBird's buttons …). Values
  // are already collected by then; elements with their own hx-disabled-elt are left be.
  const BUSY = "data-htmx-busy";
  document.addEventListener("htmx:beforeRequest", (event) => {
    const element = event.detail?.elt;
    if (!element?.matches || polling(element) || element.hasAttribute("hx-disabled-elt")) return;
    const buttons = element.matches("form")
      ? element.querySelectorAll("button:not([disabled])")
      : element.matches("button:not([disabled])")
        ? [element]
        : [];
    for (const button of buttons) {
      button.disabled = true;
      button.setAttribute(BUSY, "");
    }
  });
  document.addEventListener("htmx:afterRequest", (event) => {
    const element = event.detail?.elt;
    if (!element?.matches) return;
    const buttons = element.matches(`[${BUSY}]`) ? [element] : element.querySelectorAll(`[${BUSY}]`);
    for (const button of buttons) {
      button.disabled = false;
      button.removeAttribute(BUSY);
    }
  });

  // Plain (non-HTMX) forms: once sent, their buttons wait, so a second click can't send
  // it again while the next page loads. After the event, so the clicked button's name
  // and value still go with the form. Back again after 10 s (a download keeps the page),
  // and when the browser brings the page back from its back/forward cache.
  const LOCKED = "data-submit-locked";
  function unlock() {
    for (const button of document.querySelectorAll(`[${LOCKED}]`)) {
      button.disabled = false;
      button.removeAttribute(LOCKED);
      button.removeAttribute("aria-busy");
    }
  }
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
    if (form.method !== "post" || form.hasAttribute("hx-post")) return;
    const submitter = event.submitter;
    window.setTimeout(() => {
      for (const button of form.querySelectorAll('button, input[type="submit"]')) {
        if (button.disabled) continue;
        button.disabled = true;
        button.setAttribute(LOCKED, "");
      }
      submitter?.setAttribute("aria-busy", "true");
      window.setTimeout(unlock, 10000);
    });
  });
  // The same for an HTMX form whose answer opened another page: htmx leaves its spinner
  // on and its button off for the trip, and Back brought the page back like that for good.
  function wake() {
    for (const element of document.querySelectorAll(".htmx-request, [data-disabled-by-htmx]")) {
      const own = element["htmx-internal-data"];
      if (own) own.requestCount = 0;
      element.classList.remove("htmx-request");
      if (element.hasAttribute("data-disabled-by-htmx")) element.disabled = false;
      element.removeAttribute("data-disabled-by-htmx");
    }
  }

  // Back to a list (data-fresh) after changing something: the browser shows the list it
  // kept, with the job still "Not checked". It's loaded again then, and only then, so
  // Back stays instant when nothing changed. `changes` counts what this tab did.
  const CHANGES = "shortlist.changes";
  function stored(key) {
    try {
      return window.sessionStorage.getItem(key) || "0";
    } catch {
      return "0"; // no storage: lists stay as the browser kept them
    }
  }
  function store(key, value) {
    try {
      window.sessionStorage.setItem(key, value);
    } catch {}
  }
  const changed = () => store(CHANGES, String(Number(stored(CHANGES)) + 1));
  document.addEventListener("shortlist:changed", changed); // a check began or ended (run.js)
  document.addEventListener("submit", (event) => {
    if (event.target.method === "post" && !event.defaultPrevented) changed();
  });
  document.addEventListener("htmx:afterRequest", (event) => {
    if (event.detail?.requestConfig?.verb !== "get" && event.detail?.successful) changed();
  });
  window.addEventListener("pageshow", (event) => {
    const back = event.persisted || performance.getEntriesByType("navigation")[0]?.type === "back_forward";
    if (document.querySelector("[data-fresh]")) {
      const seen = "shortlist.seen:" + window.location.pathname + window.location.search;
      const stale = back && stored(seen) !== stored(CHANGES);
      if (stale || !back) store(seen, stored(CHANGES));
      if (stale) {
        window.location.reload();
        return;
      }
    }
    if (event.persisted) {
      unlock();
      wake();
    }
  });

  // Buttons that ask first (no inline handlers under the CSP). Here, not in outreach.js:
  // "Delete this key" is on a page without it, and deleted at once.
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("button[data-confirm]");
    if (button && !window.confirm(button.dataset.confirm)) event.preventDefault();
  });

  // Signing in (or starting the demo) gives the browser a new CSRF cookie, so a page
  // that was already open (the back button, another tab) holds an old token and its
  // next form or button would be refused. Django also accepts the cookie's own value,
  // so every request takes the token from the cookie at the moment it's sent.
  function csrfCookie() {
    return document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] || "";
  }
  document.addEventListener(
    "submit",
    (event) => {
      const token = csrfCookie();
      const field = event.target?.querySelector?.('input[name="csrfmiddlewaretoken"]');
      if (token && field) field.value = token;
    },
    true,
  );
  document.addEventListener("htmx:configRequest", (event) => {
    const token = csrfCookie();
    if (!token) return;
    event.detail.headers["X-CSRFToken"] = token;
    const data = event.detail.formData;
    if (data?.has?.("csrfmiddlewaretoken")) data.set("csrfmiddlewaretoken", token);
  });

  // "Copy link", for opening the page in a real browser (includes/google_signin.html).
  // Not "copy-link": that's run.js's, for a resume's share link, and both would answer.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest?.('[data-action="copy-page-link"]');
    if (!button) return;
    try {
      await navigator.clipboard.writeText(window.location.href);
      button.textContent = "Link copied";
    } catch {
      button.textContent = window.location.host; // no clipboard here: show it to type
    }
  });

  // The demo's "read-only" notice floats at the bottom of the screen, near whatever
  // was tapped, and goes again after a few seconds.
  let noticeTimer = 0;
  document.addEventListener("htmx:afterSwap", (event) => {
    const notice = event.detail?.target;
    if (notice?.id !== "demo-notice") return;
    window.clearTimeout(noticeTimer);
    noticeTimer = window.setTimeout(() => notice.replaceChildren(), 6000);
  });

  // The AI service sleeps when nobody uses it, and its first answer then takes a few
  // seconds longer. The first touch of a form that ends in an AI call (the resume upload,
  // a new job, application answers) wakes it, so it's ready by the time the form is sent.
  // It stays up for about five minutes, so a touch after four asks again.
  const AWAKE_MS = 4 * 60 * 1000;
  let wokenAt = -Infinity;
  for (const type of ["pointerdown", "focusin", "dragenter"]) {
    document.addEventListener(type, (event) => {
      const url = event.target?.closest?.("[data-wakes-ai]")?.dataset.wakesAi;
      if (!url || performance.now() - wokenAt < AWAKE_MS) return;
      wokenAt = performance.now();
      fetch(url + "/health?warm=1").catch(() => {});
    });
  }

  // The resume drop zone (onboarding): a dropped file goes into the zone's file input,
  // and the chosen file's name replaces the prompt. Delegated, so it keeps working after
  // HTMX swaps the form back in with an error.
  function zoneOf(event) {
    return event.target?.closest?.("[data-dropzone]");
  }

  function showChoice(zone) {
    const input = zone.querySelector('input[type="file"]');
    const line = zone.querySelector("[data-dropzone-name]");
    const file = input?.files?.[0];
    if (!line) return;
    line.textContent = file ? file.name : line.dataset.prompt || "";
    zone.toggleAttribute("data-chosen", Boolean(file));
  }

  document.addEventListener("change", (event) => {
    const zone = zoneOf(event);
    if (zone) showChoice(zone);
  });
  for (const type of ["dragenter", "dragover"]) {
    document.addEventListener(type, (event) => {
      const zone = zoneOf(event);
      if (!zone) return;
      event.preventDefault();
      zone.setAttribute("data-over", "");
    });
  }
  document.addEventListener("dragleave", (event) => {
    const zone = zoneOf(event);
    if (zone && !zone.contains(event.relatedTarget)) zone.removeAttribute("data-over");
  });
  document.addEventListener("drop", (event) => {
    const zone = zoneOf(event);
    if (!zone) return;
    event.preventDefault();
    zone.removeAttribute("data-over");
    const input = zone.querySelector('input[type="file"]');
    const files = event.dataTransfer?.files;
    if (input && files?.length) {
      input.files = files;
      showChoice(zone);
    }
  });
})();
