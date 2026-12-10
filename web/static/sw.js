// SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
/* Shortlist's service worker: shows reminder notifications (tracker/webpush.py) and
   opens the page they point to. It caches nothing. Served at /sw.js (scope "/"): on
   Vercel by a rewrite to this file on the CDN (vercel.json), elsewhere by Django. */
"use strict";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (error) {
    data = {};
  }
  const path = typeof data.url === "string" && data.url.startsWith("/") ? data.url : "/";
  event.waitUntil(
    self.registration.showNotification(data.title || "Shortlist", {
      body: data.body || "",
      icon: "/static/img/brand/icon-192.png",
      tag: data.tag || "shortlist-reminder",
      data: { url: path },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data?.url || "/", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      for (const client of windows) {
        if (new URL(client.url).origin === self.location.origin && "focus" in client) {
          return client
            .focus()
            .then((focused) => focused.navigate(target))
            .catch(() => self.clients.openWindow(target));
        }
      }
      return self.clients.openWindow(target);
    }),
  );
});
