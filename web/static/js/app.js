// Every page: when an HTMX request fails, say so (delta 2026-12-08).
//
// HTMX doesn't draw a 4xx or 5xx reply, so without this a server error, a timeout or a
// lost connection leaves a button that stops spinning and nothing else. Form errors come
// back as 422, which base.html's htmx-config tells HTMX to draw like any other reply; this
// is only for the failures nothing else shows. Background polling (hx-trigger "every …")
// is left alone: it retries by itself. Text is only ever set with textContent.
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

  function show(event, text) {
    if (polling(event.detail?.elt)) return;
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
  });
})();
