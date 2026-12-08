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
