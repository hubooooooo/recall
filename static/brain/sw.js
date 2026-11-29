// Recall service worker: makes /brain installable and shows Web Push notifications.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = { title: "Recall", body: "" };
  try { data = event.data ? event.data.json() : data; } catch { data.body = event.data ? event.data.text() : ""; }
  event.waitUntil(self.registration.showNotification(data.title || "Recall", {
    body: data.body || "", data: { url: data.url || "/brain" }, tag: data.tag || undefined,
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(event.notification.data?.url || "/brain", self.location.origin).href;
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
    for (const win of wins) if (win.url.startsWith(self.location.origin)) { win.navigate(url); return win.focus(); }
    return self.clients.openWindow(url);
  }));
});
