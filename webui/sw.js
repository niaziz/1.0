"use strict";
// Runs in the browser without the page. Shows who went live.

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

function show({ id, name, text }) {
  if (text) return self.registration.showNotification(text, { tag: `live-${id}`, body: "Click to open the recorder.", data: "/" });
  return self.registration.showNotification(
    name ? `${name} is live` : "Notifications work",
    {
      // The tag keeps a repeated alert from showing twice.
      tag: `live-${id}`,
      body: name ? "Click to watch on TikTok." : "You will hear when a creator goes live.",
      data: /^@[\w.]+$/.test(name) ? `https://www.tiktok.com/${name}/live` : "/",
    },
  );
}

self.addEventListener("message", (event) => event.waitUntil(show(event.data)));

self.addEventListener("push", (event) => {
  event.waitUntil((async () => {
    let alerts = [];
    try {
      alerts = await (await fetch("/api/alerts")).json();
    } catch {
      // Chrome expects a notification for every push, so show one below.
    }
    if (!alerts.length) alerts = [{ id: 0, name: "A creator you watch" }];
    await Promise.all(alerts.map(show));
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow(event.notification.data));
});
