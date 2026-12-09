// Settings → Reminders → "Notifications on this device" (shortlist/tracker/webpush.py).
// Turning it on asks the browser for permission, registers /sw.js, subscribes with
// Shortlist's public key and sends the subscription to the server; turning it off
// undoes both. The state shown is this browser's own. Text is only set with textContent.
(() => {
  "use strict";

  const card = document.getElementById("reminders-card");
  if (!card || !card.dataset.pushKey) return;

  const status = card.querySelector("[data-push-status]");
  const text = card.querySelector("[data-push-text]");
  const dot = status.querySelector(".dot");
  const onButton = card.querySelector("[data-push-on]");
  const offButton = card.querySelector("[data-push-off]");
  const testButton = card.querySelector("[data-push-test]");
  const hint = card.querySelector("[data-push-hint]");
  const note = card.querySelector("[data-push-note]");

  const supported =
    "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const appleMobile =
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const standalone =
    window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  function show(state, message) {
    text.textContent = message;
    dot.className = "dot " + (state === "on" ? "text-emerald-400" : state === "blocked" ? "text-amber-400" : "text-ink-600");
    status.classList.toggle("text-emerald-300", state === "on");
    status.classList.toggle("text-ink-400", state !== "on");
    onButton.hidden = state !== "off";
    offButton.hidden = state !== "on";
    testButton.hidden = state !== "on";
  }

  function say(message, isError) {
    note.textContent = message;
    note.className = "mt-3 " + (isError ? "alert-error" : "toast");
    note.hidden = !message;
  }

  function keyBytes(base64url) {
    const padded = (base64url + "===".slice((base64url.length + 3) % 4))
      .replace(/-/g, "+")
      .replace(/_/g, "/");
    return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
  }

  function deviceName() {
    const ua = navigator.userAgent;
    const browser = /Edg\//.test(ua)
      ? "Edge"
      : /SamsungBrowser/.test(ua)
        ? "Samsung Internet"
        : /Firefox\//.test(ua)
          ? "Firefox"
          : /Chrome\//.test(ua)
            ? "Chrome"
            : /Safari\//.test(ua)
              ? "Safari"
              : "Browser";
    const system = /Android/.test(ua)
      ? "Android"
      : appleMobile
        ? "iPhone or iPad"
        : /Windows/.test(ua)
          ? "Windows"
          : /Mac OS X/.test(ua)
            ? "Mac"
            : /Linux/.test(ua)
              ? "Linux"
              : "";
    return system ? `${browser} on ${system}` : browser;
  }

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": card.dataset.csrf },
      body: JSON.stringify(body || {}),
    });
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      data = {};
    }
    if (!response.ok) throw new Error(data.error || "Something went wrong. Try again.");
    return data;
  }

  async function registration() {
    await navigator.serviceWorker.register("/sw.js");
    return navigator.serviceWorker.ready;
  }

  async function current() {
    const found = await navigator.serviceWorker.getRegistration("/");
    return found ? found.pushManager.getSubscription() : null;
  }

  async function refresh() {
    if (!supported) {
      show("none", "This browser can't show notifications");
      hint.hidden = !appleMobile || standalone;
      return;
    }
    if (Notification.permission === "denied") {
      show("blocked", "Blocked in this browser's settings. Allow notifications for this site, then reload.");
      return;
    }
    const subscription = await current();
    if (subscription) {
      show("on", "On for this device");
      // Keep the server's copy in step (it drops subscriptions a push service rejects).
      post(card.dataset.subscribeUrl, { ...subscription.toJSON(), device: deviceName() }).catch(
        () => {},
      );
    } else {
      show("off", "Off on this device");
    }
  }

  async function turnOn() {
    onButton.disabled = true;
    say("");
    try {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        await refresh();
        if (permission === "default") say("Notifications weren't allowed. Tap Turn on to ask again.", true);
        return;
      }
      const ready = await registration();
      const key = keyBytes(card.dataset.pushKey);
      let subscription = await ready.pushManager.getSubscription();
      if (subscription) await subscription.unsubscribe(); // it may use an older key
      subscription = await ready.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      await post(card.dataset.subscribeUrl, { ...subscription.toJSON(), device: deviceName() });
      show("on", "On for this device");
      say("Done. Tap Send a test to see one.");
    } catch (error) {
      say(error.message || "That didn't work. Try again.", true);
      await refresh().catch(() => {});
    } finally {
      onButton.disabled = false;
    }
  }

  async function turnOff() {
    offButton.disabled = true;
    say("");
    try {
      const subscription = await current();
      if (subscription) {
        await post(card.dataset.removeUrl, { endpoint: subscription.endpoint });
        await subscription.unsubscribe();
      }
      show("off", "Off on this device");
    } catch (error) {
      say(error.message || "That didn't work. Try again.", true);
    } finally {
      offButton.disabled = false;
    }
  }

  async function test() {
    testButton.disabled = true;
    say("");
    try {
      await post(card.dataset.testUrl);
      say("Sent. It should appear in a few seconds.");
    } catch (error) {
      say(error.message, true);
    } finally {
      testButton.disabled = false;
    }
  }

  onButton.addEventListener("click", turnOn);
  offButton.addEventListener("click", turnOff);
  testButton.addEventListener("click", test);
  refresh().catch(() => show("none", "Couldn't check this browser"));
})();
