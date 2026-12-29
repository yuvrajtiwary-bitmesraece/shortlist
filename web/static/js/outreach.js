// SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Messages and settings (spec 3.8, 3.10, 3.16): copy buttons with a toast, live
// character and word counters, and the "Open in Gmail" link kept in step with edits to
// the email (addressed to `data-email-to`, the address on the card). Everything is
// delegated from document, so it also works on parts HTMX swaps in. Text is only ever
// set with textContent.
(() => {
  "use strict";

  const GMAIL = "https://mail.google.com/mail/?view=cm&fs=1";
  const MAX_URL_CHARS = 2000; // shortlist/outreach/gmail.py keeps the same rule

  let toastTimer = 0;
  function toast(message) {
    let box = document.getElementById("toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "toast";
      box.className = "toast-float";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    box.textContent = message;
    box.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      box.hidden = true;
    }, 2500);
  }

  async function copy(text, field) {
    try {
      await navigator.clipboard.writeText(text);
      toast("Copied.");
    } catch {
      if (field) field.select();
      toast("Press Ctrl+C to copy.");
    }
  }

  function words(text) {
    const found = text.trim().match(/\S+/g);
    return found ? found.length : 0;
  }

  function updateCounter(field) {
    const counter = document.querySelector(`[data-count-for="${field.id}"]`);
    if (!counter) return;
    const wordLimit = Number(field.dataset.wordLimit || 0);
    const charLimit = Number(field.dataset.limit || field.getAttribute("maxlength") || 0);
    let over = false;
    if (wordLimit) {
      const count = words(field.value);
      counter.textContent = `${count} / ${wordLimit} words`;
      over = count > wordLimit;
    } else {
      const count = field.value.length;
      counter.textContent = charLimit ? `${count} / ${charLimit}` : String(count);
      over = Boolean(charLimit) && count > charLimit;
    }
    counter.classList.toggle("counter-over", over);
  }

  function gmailUrl(to, subject, body) {
    const q = encodeURIComponent;
    return `${GMAIL}&to=${q(to)}&su=${q(subject)}&body=${q(body)}`;
  }

  function fitGmail(to, subject, body) {
    const url = gmailUrl(to, subject, body);
    if (url.length < MAX_URL_CHARS) return { url, cut: false };
    const parts = body.split(" ");
    let low = 0;
    let high = parts.length;
    while (low < high) {
      const mid = Math.floor((low + high + 1) / 2);
      if (gmailUrl(to, subject, parts.slice(0, mid).join(" ").trimEnd() + "…").length < MAX_URL_CHARS) low = mid;
      else high = mid - 1;
    }
    return { url: gmailUrl(to, subject, parts.slice(0, low).join(" ").trimEnd() + "…"), cut: true };
  }

  function updateEmail(box) {
    const to = box.dataset.emailTo || "";
    const subject = box.querySelector("[data-email-subject]")?.value || "";
    const body = box.querySelector("[data-email-body]")?.value || "";
    const fitted = fitGmail(to, subject, body);
    const gmail = box.querySelector("[data-gmail]");
    if (gmail) gmail.href = fitted.url;
    const note = box.querySelector("[data-gmail-cut]");
    if (note) note.hidden = !fitted.cut;
    const mailto = box.querySelector("[data-mailto]");
    if (mailto) {
      const q = encodeURIComponent;
      mailto.href = `mailto:${q(to)}?subject=${q(subject)}&body=${q(body)}`;
    }
  }

  document.addEventListener("input", (event) => {
    const field = event.target;
    if (!(field instanceof HTMLElement)) return;
    if (field.hasAttribute("data-counter")) updateCounter(field);
    const email = field.closest("[data-email]");
    if (email) updateEmail(email);
  });

  document.addEventListener("click", (event) => {
    const button = event.target.closest(
      "button[data-copy], button[data-copy-email], button[data-copy-value]",
    );
    if (!button) return;
    if (button.hasAttribute("data-copy-value")) {
      copy(button.dataset.copyValue || "", null);
      return;
    }
    if (button.hasAttribute("data-copy-email")) {
      const box = button.closest("[data-email]");
      const subject = box?.querySelector("[data-email-subject]")?.value || "";
      const body = box?.querySelector("[data-email-body]")?.value || "";
      copy(`Subject: ${subject}\n\n${body}`, null);
      return;
    }
    const field = document.getElementById(button.dataset.copy);
    if (field) copy(field.value, field);
  });
})();

// The job page's cards are drawn again whole when anything on them is marked, or a check
// ends. What the reader had changed there comes back into the new card: the text of a
// message or an answer, the ticks beside "I applied", and what they typed under a question
// while it was being answered. Not over a text the server has written anew.
(() => {
  "use strict";

  const cards = new WeakMap(); // card -> what the reader had changed in it
  const sent = new WeakMap(); // field -> what it said when its form was sent
  let pressed = null; // {card, url} of a button whose own card is being drawn again

  const isTick = (field) => field.type === "checkbox";
  const now = (field) => (isTick(field) ? field.checked : field.value);
  const drawn = (field) => (isTick(field) ? field.defaultChecked : field.defaultValue);
  const place = (field) =>
    isTick(field)
      ? `input[name="channels"][value="${CSS.escape(field.value)}"]`
      : `#${CSS.escape(field.id)}`;

  document.addEventListener("htmx:beforeRequest", (event) => {
    const form = event.detail.elt;
    if (!form.matches?.("form")) return;
    for (const field of form.querySelectorAll("textarea[id]")) sent.set(field, field.value);
  });

  function keep(event) {
    const { target: card, shouldSwap, requestConfig: request } = event.detail;
    if (!shouldSwap || !card?.querySelectorAll) return;
    if (request?.triggeringEvent && card.contains(request.elt)) pressed = { card, url: request.path };
    const changes = [];
    for (const field of card.querySelectorAll('.message-text[id], input[name="channels"]')) {
      const typing = field === document.activeElement;
      if (now(field) === drawn(field) && !typing) continue;
      const open = Boolean(field.closest("details")?.open);
      const cursor = typing && !isTick(field) ? [field.selectionStart, field.selectionEnd] : null;
      changes.push({ at: place(field), was: drawn(field), now: now(field), open, cursor });
    }
    for (const field of card.querySelectorAll("textarea[id]:not(.message-text)")) {
      if (sent.has(field) && sent.get(field) !== field.value) {
        changes.push({ at: place(field), was: null, now: field.value, open: false });
      }
    }
    cards.set(card, changes);
  }

  function putBack(event) {
    const card = event.detail.target;
    for (const change of cards.get(card) || []) {
      const field = card.querySelector(change.at);
      if (!field || (change.was !== null && drawn(field) !== change.was)) continue;
      if (isTick(field)) field.checked = change.now;
      else field.value = change.now;
      if (change.open) field.closest("details").open = true;
      if (change.cursor) {
        field.focus({ preventScroll: true }); // htmx tried, but its fold was still closed
        field.setSelectionRange(...change.cursor);
      }
      field.dispatchEvent(new Event("input", { bubbles: true })); // its counter, the Gmail link
    }
    cards.delete(card);
    if (pressed?.card === card) refocus();
  }

  // The pressed button went with the old card, and the keyboard with it, back to the top
  // of the page. It goes to the button in its place, else to the card's title.
  function refocus() {
    const { card, url } = pressed;
    pressed = null;
    if (document.activeElement !== document.body) return;
    const again = card.querySelector(`[hx-post="${CSS.escape(url)}"]`);
    const button = again?.matches("form") ? again.querySelector("button:not([disabled])") : again;
    const next = button || card.querySelector("h2");
    if (next?.matches("h2")) next.tabIndex = -1;
    next?.focus({ preventScroll: true });
  }

  document.addEventListener("htmx:beforeSwap", keep);
  document.addEventListener("htmx:oobBeforeSwap", keep);
  document.addEventListener("htmx:afterSwap", putBack);
  document.addEventListener("htmx:oobAfterSwap", putBack);
})();

// The job page: the card you pressed something in stays where it is on screen when a
// card above it is redrawn. "Find HR emails" also redraws the people card above it
// (their likely addresses come from the same look), and that card's own notes and
// emails load right after; each can grow it by a screen or more. The browser's own
// scroll anchoring can't help when its anchor is inside the card being replaced, so the
// page jumped up to the people. Cards carry `data-keep-place`.
(() => {
  "use strict";

  let working = null; // the card the user last pressed a button in
  let saved = null; // {top} while a card above `working` is swapped

  function cardOf(element) {
    return element?.closest?.("[data-keep-place]") || null;
  }

  // Only what the user pressed picks the card; parts that load by themselves don't.
  document.addEventListener("htmx:beforeRequest", (event) => {
    const how = event.detail.requestConfig?.triggeringEvent?.type;
    if (how === "click" || how === "submit") working = cardOf(event.detail.elt);
  });

  function above(target) {
    if (!working?.isConnected || !target || target === working) return false;
    if (target.contains(working) || working.contains(target)) return false;
    return Boolean(target.compareDocumentPosition(working) & Node.DOCUMENT_POSITION_FOLLOWING);
  }

  function before(event) {
    if (event.detail.shouldSwap === false || !above(event.detail.target)) return;
    saved = { top: working.getBoundingClientRect().top };
    // Ours alone: the browser's anchoring would move the page a second time.
    document.documentElement.style.overflowAnchor = "none";
  }

  function after() {
    if (!saved) return;
    const moved = working.getBoundingClientRect().top - saved.top;
    saved = null;
    if (moved) window.scrollBy({ top: moved, behavior: "instant" });
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (!saved) document.documentElement.style.overflowAnchor = "";
      }),
    );
  }

  document.addEventListener("htmx:oobBeforeSwap", before);
  document.addEventListener("htmx:oobAfterSwap", after);
  document.addEventListener("htmx:beforeSwap", before);
  document.addEventListener("htmx:afterSwap", after);
})();
