import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const scope = "https://ailove.test/mobile/";
const source = readFileSync(new URL("../public/sw.js", import.meta.url), "utf8");

function loadWorker({ fetch, caches, clients, showNotification, skipWaiting } = {}) {
  const handlers = new Map();
  runInNewContext(source, {
    URL, URLSearchParams, Request, Response, fetch, caches,
    self: {
      registration: { scope, showNotification },
      clients,
      skipWaiting,
      addEventListener: (name, handler) => handlers.set(name, handler),
    },
  });
  return handlers;
}

test("worker activates only on explicit update request", async () => {
  let activated = 0;
  const onMessage = loadWorker({ skipWaiting: async () => { activated++; } }).get("message");
  let task;
  onMessage({ data: { type: "unknown" }, waitUntil: promise => { task = promise; } });
  assert.equal(activated, 0);
  onMessage({ data: { type: "ACTIVATE_UPDATE" }, waitUntil: promise => { task = promise; } });
  await task;
  assert.equal(activated, 1);
});

test("the offline fallback handles only GET navigation to the application shell", async () => {
  const fallback = new Response("offline");
  const onFetch = loadWorker({
    fetch: async () => { throw new TypeError("offline"); },
    caches: { open: async () => ({ match: async (url) => {
      assert.equal(url, `${scope}offline.html`);
      return fallback;
    } }) },
  }).get("fetch");

  let response;
  const dispatch = (url, method = "GET", mode = "navigate") => onFetch({
    request: { url, method, mode },
    respondWith: (result) => { response = result; },
  });

  dispatch(`${scope}api/chat`);
  dispatch("https://ailove.test/api/user/me");
  dispatch("https://outside.test/mobile/");
  dispatch(scope, "POST");
  dispatch(scope, "GET", "cors");
  assert.equal(response, undefined);

  dispatch(`${scope}?retry=1`);
  assert.equal(await response, fallback);
});

test("push notifications keep message contents private and open the chat route", async () => {
  let notification;
  let destination;
  let closed = false;
  let task;
  const handlers = loadWorker({
    showNotification: async (title, options) => { notification = { title, options }; },
    clients: { matchAll: async () => [], openWindow: async (url) => { destination = url; } },
  });
  const waitUntil = (promise) => { task = promise; };

  handlers.get("push")({ waitUntil, data: { text: () => "private message" } });
  await task;
  assert.equal(notification.title, "遇见");
  assert.equal(notification.options.body, "你有一条新的聊天消息。");

  handlers.get("notificationclick")({ waitUntil, notification: { close: () => { closed = true; } } });
  await task;
  assert.equal(closed, true);
  assert.equal(destination, `${scope}#/chat`);
});

test("a notification reuses an open mobile app window", async () => {
  const navigatedWindow = { focus: async () => { focused = true; } };
  let focused = false;
  const onClick = loadWorker({ clients: {
    matchAll: async () => [{
      url: `${scope}#/home`,
      navigate: async (url) => {
        assert.equal(url, `${scope}#/chat`);
        return navigatedWindow;
      },
    }],
    openWindow: async () => assert.fail("a second window should not open"),
  } }).get("notificationclick");
  let task;
  onClick({ waitUntil: (promise) => { task = promise; }, notification: { close() {} } });
  await task;
  assert.equal(focused, true);
});

test("push click preserves validated IDs and ignores links supplied in the payload", async () => {
  let task;
  let shown;
  let destination;
  const notificationId = "7a574f42-b92e-451c-b892-49fadb1785c7";
  const handlers = loadWorker({
    showNotification: async (_title, options) => { shown = options; },
    clients: { matchAll: async () => [], openWindow: async (url) => { destination = url; } },
  });
  const waitUntil = (promise) => { task = promise; };
  handlers.get("push")({ waitUntil, data: { json: () => ({
    kind: "test", notification_id: notificationId, message_id: "../secret", deep_link: "https://outside.test/",
  }) } });
  await task;
  assert.equal(shown.body, "这是一条测试通知。");
  assert.equal(shown.tag, notificationId);
  handlers.get("notificationclick")({ waitUntil, notification: { close() {}, data: shown.data } });
  await task;
  assert.equal(destination, `${scope}#/chat?notification=${notificationId}`);
});
