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

self.addEventListener("message", (event) => {
  if (event.data?.type === "ACTIVATE_UPDATE") event.waitUntil(self.skipWaiting());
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
  let payload;
  try { payload = event.data?.json(); } catch { /* Use the default private notification for older payloads. */ }
  event.waitUntil(self.registration.showNotification("遇见", {
    body: payload?.kind === "test" ? "这是一条测试通知。" : "你有一条新的聊天消息。",
    icon: new URL("icons/icon-192.png", scope).href,
    tag: validId(payload?.notification_id),
    data: { notificationId: validId(payload?.notification_id), messageId: validId(payload?.message_id) },
  }));
});

function validId(value) {
  return typeof value === "string" && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value)
    ? value : undefined;
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(openChat(event.notification.data));
});

async function openChat(data) {
  const query = new URLSearchParams();
  const notificationId = validId(data?.notificationId);
  const messageId = validId(data?.messageId);
  if (notificationId) query.set("notification", notificationId);
  if (messageId) query.set("message", messageId);
  const chat = new URL(query.size ? `#/chat?${query}` : "#/chat", scope).href;
  const windows = await self.clients.matchAll({ type: "window" });
  const existing = windows.find(({ url }) => {
    const location = new URL(url);
    return location.origin === scope.origin && location.pathname === scope.pathname;
  });
  const chatWindow = await existing?.navigate(chat);
  if (chatWindow) await chatWindow.focus();
  else await self.clients.openWindow(chat);
}
