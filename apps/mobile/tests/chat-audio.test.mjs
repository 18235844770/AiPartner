import assert from "node:assert/strict";
import test from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { createPinia, setActivePinia } from "pinia";
import { createServer } from "vite";
import { effectScope } from "vue";

test("synthesizes completed replies in order and respects the voice switch", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false }, appType: "custom" });
  t.after(() => vite.close());
  const { bindAccount } = await vite.ssrLoadModule("/src/services/account.ts");
  const { useWorkspaceStore } = await vite.ssrLoadModule("/src/stores/workspace.ts");
  const { useDialogueStore } = await vite.ssrLoadModule("/src/stores/dialogue.ts");
  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const preferences = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: { getItem: (key) => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value) },
  });
  t.after(() => {
    if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage);
    else delete globalThis.localStorage;
  });
  setActivePinia(createPinia());
  const workspace = useWorkspaceStore();
  const dialogue = useDialogueStore();
  const spokenReplies = [];
  const unsubscribe = dialogue.subscribeToReplies((id) => spokenReplies.push(id));
  t.after(unsubscribe);

  const reply = (id, sequence_number, extra = {}) => ({
    id, sequence_number, sender_type: "companion", content: "你好", status: "completed",
    created_at: "2026-12-05T00:00:00Z", audio_url: null, ...extra,
  });
  const requests = [];
  let stream;
  t.after(() => {
    workspace.phase = "signed-out";
    stream?.close();
  });
  let releaseFirst;
  const firstResponse = new Promise((resolve) => { releaseFirst = resolve; });
  t.mock.method(globalThis, "fetch", async (url, init) => {
    if (url === "/api/chat/messages") return Response.json({ messages: [reply("old", 1)], has_more: false });
    if (url === "/api/companion/state") return Response.json({ emotion: { primary: "calm" } });
    if (url.startsWith("/api/chat/stream?")) {
      return new Response(new ReadableStream({ start(controller) { stream = controller; } }));
    }
    const id = url.match(/^\/api\/chat\/messages\/(.+)\/audio$/)?.[1];
    assert.ok(id);
    assert.equal(init.method, "POST");
    requests.push(id);
    if (id === "first") await firstResponse;
    return Response.json({ message_id: id, audio_url: `/api/chat/audio/${id}` });
  });

  const until = async (ready) => {
    for (let i = 0; i < 100 && !ready(); i++) await delay(5);
    assert.ok(ready());
  };
  bindAccount("user", new AbortController().signal, () => {});
  workspace.user = { id: "user" };
  workspace.companion = { id: "companion" };
  workspace.phase = "ready";
  await until(() => stream);
  const emit = (message) => stream.enqueue(new TextEncoder().encode(`event: message.persisted\ndata: ${JSON.stringify(message)}\n\n`));
  emit(reply("user-message", 2, { sender_type: "user" }));
  emit(reply("partial", 3, { status: "generating" }));
  emit(reply("first", 4));
  emit(reply("first", 4));
  emit(reply("second", 5));
  await until(() => requests.length > 0);
  assert.deepEqual(requests, ["first"]);
  releaseFirst();
  await until(() => dialogue.messages.find((message) => message.id === "second")?.audioUrl);
  assert.deepEqual(requests, ["first", "second"]);
  assert.deepEqual(spokenReplies, ["first", "second"]);
  assert.equal(dialogue.messages.find((message) => message.id === "first").audioUrl, "/api/chat/audio/first");

  assert.equal(workspace.voiceEnabled, true);
  workspace.setVoiceEnabled(false);
  const restoredWorkspace = useWorkspaceStore(createPinia());
  restoredWorkspace.user = { id: "user" };
  assert.equal(restoredWorkspace.voiceEnabled, false);
  restoredWorkspace.user = { id: "other-user" };
  assert.equal(restoredWorkspace.voiceEnabled, true);
  emit(reply("muted", 6));
  await until(() => dialogue.messages.some((message) => message.id === "muted"));
  workspace.setVoiceEnabled(true);
  emit(reply("re-enabled", 7));
  await until(() => dialogue.messages.find((message) => message.id === "re-enabled")?.audioUrl);
  assert.deepEqual(requests, ["first", "second", "re-enabled"]);
  assert.deepEqual(spokenReplies, ["first", "second", "re-enabled"]);

  assert.equal(await dialogue.getMessageAudio("first"), "/api/chat/audio/first");
  const replays = await Promise.all([dialogue.getMessageAudio("old"), dialogue.getMessageAudio("old")]);
  assert.deepEqual(replays, ["/api/chat/audio/old", "/api/chat/audio/old"]);
  assert.deepEqual(requests, ["first", "second", "re-enabled", "old"]);
});

test("plays queued replies automatically after audio is unlocked, one at a time", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false }, appType: "custom" });
  t.after(() => vite.close());
  const { bindAccount } = await vite.ssrLoadModule("/src/services/account.ts");
  const { useChatPlayback } = await vite.ssrLoadModule("/src/composables/useChatPlayback.ts");
  bindAccount("user", new AbortController().signal, () => {});

  const lookup = [];
  const sources = [];
  let resumeAudio;
  const ready = new Promise((resolve) => { resumeAudio = resolve; });
  class TestAudioContext {
    state = "suspended";
    async resume() { await ready; this.state = "running"; }
    async decodeAudioData(bytes) { return bytes; }
    createBufferSource() {
      return {
        connect() {}, disconnect() {},
        start() { sources.push(this); },
        stop() { this.stopped = true; },
      };
    }
    async close() {}
  }
  const originalAudioContext = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");
  Object.defineProperty(globalThis, "AudioContext", { configurable: true, value: TestAudioContext });
  const scope = effectScope();
  t.after(() => {
    scope.stop();
    if (originalAudioContext) Object.defineProperty(globalThis, "AudioContext", originalAudioContext);
    else delete globalThis.AudioContext;
  });
  t.mock.method(globalThis, "fetch", async () => new Response(new Uint8Array([1])));
  const player = scope.run(() => useChatPlayback(async (id) => {
    lookup.push(id);
    return `/api/chat/audio/${id}`;
  }));

  player.enqueue("first");
  player.enqueue("second");
  player.enqueue("second");
  assert.deepEqual(lookup, []);
  resumeAudio();
  await delay(0);
  assert.equal(sources.length, 1);
  assert.deepEqual(lookup, ["first"]);
  sources[0].onended();
  await delay(0);
  assert.equal(sources.length, 2);
  assert.deepEqual(lookup, ["first", "second"]);
  player.enqueue("third");
  player.stop();
  assert.equal(sources[1].stopped, true);
  assert.equal(player.activeMessageId.value, undefined);
  assert.deepEqual(lookup, ["first", "second"]);
});
