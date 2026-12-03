const cachePrefix = "ailove-mobile-offline-";
const cacheName = `${cachePrefix}v1`;
const scope = new URL(self.registration.scope);
const offlinePage = new URL("offline.html", scope).href;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(cacheName).then((cache) => cache.add(new Request(offlinePage, { cache: "reload" }))));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(activate());
});

async function activate() {
  const names = await caches.keys();
  const oldCaches = names.filter((name) => name.startsWith(cachePrefix) && name !== cacheName);
  await Promise.all(oldCaches.map((name) => caches.delete(name)));
  await self.clients.claim();
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || event.request.mode !== "navigate"
    || url.origin !== scope.origin || url.pathname !== scope.pathname) return;
  event.respondWith(fetch(event.request).catch(async () => {
    const cache = await caches.open(cacheName);
    return (await cache.match(offlinePage)) ?? Response.error();
  }));
});

self.addEventListener("push", (event) => {
  event.waitUntil(self.registration.showNotification("遇见", {
    body: "你有一条新的聊天消息。",
    icon: new URL("icons/icon-192.png", scope).href,
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(openChat());
});

async function openChat() {
  const chat = new URL("#/chat", scope).href;
  const windows = await self.clients.matchAll({ type: "window" });
  const existing = windows.find(({ url }) => {
    const location = new URL(url);
    return location.origin === scope.origin && location.pathname === scope.pathname;
  });
  const chatWindow = await existing?.navigate(chat);
  if (chatWindow) await chatWindow.focus();
  else await self.clients.openWindow(chat);
}
