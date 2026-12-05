import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";

import { expressionForEmotion } from "@/domain/expression";
import {
  getChatState, listHistory, readChatStream, retryChat, sendChat, synthesizeChatAudio,
  type AccountMessage, type MessageAudio, type TurnStatus,
} from "@/services/chat";
import { errorText } from "@/services/http";
import type { StateResponse } from "@/types/api";
import type { ChatMessageItem } from "@/types/chat";

import { useWorkspaceStore } from "./workspace";

export const useDialogueStore = defineStore("dialogue", () => {
  const workspace = useWorkspaceStore();
  const history = ref(new Map<string, AccountMessage>());
  const previews = ref(new Map<string, ChatMessageItem>());
  const turns = ref(new Map<string, TurnStatus>());
  const loading = ref(false);
  const submitting = ref(false);
  const error = ref("");
  const emotion = ref("");
  const draft = ref("");
  const hasOlder = ref(false);
  const loadingOlder = ref(false);
  let streamController = new AbortController();
  let audioQueue = Promise.resolve();
  const queuedAudio = new Map<string, Promise<string | null>>();
  const replyListeners = new Set<(messageId: string) => void>();
  let cursor = 0;
  let sendAttempt: { content: string; image?: File; id: string } | undefined;

  const sortedHistory = computed(() => [...history.value.values()].sort((a, b) => a.sequence_number - b.sequence_number));
  const messages = computed<ChatMessageItem[]>(() => {
    const items = sortedHistory.value.flatMap((message): ChatMessageItem[] => {
      if (message.sender_type !== "user" && message.sender_type !== "companion") return [];
      const turn = message.turn_id ? turns.value.get(message.turn_id) : undefined;
      return [{
        id: message.id, role: message.sender_type, text: message.content, status: message.status,
        createdAt: message.created_at,
        imageUrl: message.image_url ?? undefined,
        audioUrl: message.audio_url ?? undefined,
        retryTurnId: message.sender_type === "user" && turn?.status === "failed" ? turn.turn_id : undefined,
      }];
    });
    return [...items, ...previews.value.values()];
  });
  const sending = computed(() => submitting.value || [...turns.value.values()].some((turn) => ["pending", "running"].includes(turn.status)));
  const typing = computed(() => sending.value && !previews.value.size);
  const readingImage = computed(() => !previews.value.size && sortedHistory.value.some((message) => {
    const status = message.turn_id ? turns.value.get(message.turn_id)?.status : undefined;
    return Boolean(message.image_url && (status === "pending" || status === "running"));
  }));
  const expression = computed(() => sending.value ? "thinking" : expressionForEmotion(emotion.value));
  const statusLine = computed(() => [...sortedHistory.value].reverse()
    .find((item) => item.sender_type === "companion" && item.status === "completed")?.content ?? "");

  function merge(message: AccountMessage, advance = false): void {
    const audioUrl = message.audio_url ?? history.value.get(message.id)?.audio_url ?? null;
    history.value.set(message.id, { ...message, audio_url: audioUrl });
    previews.value.delete(message.id);
    if (advance) cursor = Math.max(cursor, message.sequence_number);
  }

  function updateAudio({ message_id, audio_url }: MessageAudio): void {
    const message = history.value.get(message_id);
    if (message) history.value.set(message_id, { ...message, audio_url });
  }

  async function getMessageAudio(messageId: string): Promise<string | null> {
    const message = history.value.get(messageId);
    if (!workspace.voiceEnabled || message?.sender_type !== "companion" || message.status !== "completed" || !message.content.trim()) return null;
    if (message.audio_url) return message.audio_url;
    const queued = queuedAudio.get(messageId);
    if (queued) return queued;

    const signal = streamController.signal;
    // The account API allows one synthesis request per companion at a time.
    const request = audioQueue.then(async () => {
      try {
        if (signal.aborted || !workspace.voiceEnabled) return null;
        const existingUrl = history.value.get(messageId)?.audio_url;
        if (existingUrl) return existingUrl;
        const result = await synthesizeChatAudio(messageId, signal);
        if (signal.aborted) return null;
        updateAudio(result);
        return result.audio_url;
      } finally {
        if (!signal.aborted) queuedAudio.delete(messageId);
      }
    });
    queuedAudio.set(messageId, request);
    audioQueue = request.then(() => undefined, () => undefined);
    return request;
  }

  function applyEvent(event: string, data: string): void {
    if (event === "message.persisted") {
      const message = JSON.parse(data) as AccountMessage;
      const newReply = message.sender_type === "companion" && message.status === "completed"
        && message.content.trim() && history.value.get(message.id)?.status !== "completed";
      merge(message, true);
      if (newReply && workspace.voiceEnabled) {
        const signal = streamController.signal;
        void getMessageAudio(message.id).catch(() => {
          if (!signal.aborted) console.warn("聊天语音合成失败");
        });
        replyListeners.forEach((notify) => notify(message.id));
      }
    }
    if (event === "media.ready") updateAudio(JSON.parse(data) as MessageAudio);
    if (event === "state.updated") emotion.value = (JSON.parse(data) as StateResponse).emotion.primary;
    if (event === "turn.status") {
      const turn = JSON.parse(data) as TurnStatus;
      turns.value.set(turn.turn_id, turn);
    }
    if (event === "message.delta") {
      const { message_id: id, delta } = JSON.parse(data) as { message_id: string; delta: string };
      if (!history.value.has(id)) {
        const previous = previews.value.get(id);
        previews.value.set(id, {
          id, role: "companion", text: (previous?.text ?? "") + delta, status: "generating",
          createdAt: previous?.createdAt ?? new Date().toISOString(),
        });
      }
    }
  }

  function subscribeToReplies(notify: (messageId: string) => void): () => void {
    replyListeners.add(notify);
    return () => { replyListeners.delete(notify); };
  }

  async function follow(signal: AbortSignal): Promise<void> {
    while (!signal.aborted) {
      try {
        await readChatStream(cursor, signal, (event, data) => {
          if (!signal.aborted) applyEvent(event, data);
        });
      } catch {
        // Persisted messages are recovered from the same cursor on the next connection.
      }
      if (signal.aborted) return;
      previews.value.clear();
      await new Promise((resolve) => window.setTimeout(resolve, 1200));
    }
  }

  async function open(signal: AbortSignal): Promise<void> {
    loading.value = true;
    try {
      const page = await listHistory(signal);
      if (!signal.aborted) {
        page.messages.forEach((message) => merge(message, true));
        hasOlder.value = page.has_more;
      }
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
    } finally {
      if (!signal.aborted) loading.value = false;
    }
    if (!signal.aborted) {
      const state = await getChatState(signal).catch(() => null);
      if (!signal.aborted && state) emotion.value = state.emotion.primary;
    }
    if (!signal.aborted) void follow(signal);
  }

  async function loadOlder(): Promise<void> {
    const before = sortedHistory.value[0]?.sequence_number;
    if (!before || !hasOlder.value || loadingOlder.value) return;
    const signal = streamController.signal;
    loadingOlder.value = true;
    try {
      const page = await listHistory(signal, before);
      if (!signal.aborted) {
        page.messages.forEach((message) => merge(message));
        hasOlder.value = page.has_more;
      }
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
    } finally {
      if (!signal.aborted) loadingOlder.value = false;
    }
  }

  async function sendMessage(text: string, image?: File): Promise<boolean> {
    const content = text.trim();
    if (!workspace.scope || (!content && !image) || submitting.value) return false;
    const signal = streamController.signal;
    submitting.value = true;
    error.value = "";
    if (sendAttempt?.content !== content || sendAttempt.image !== image) {
      sendAttempt = { content, image, id: crypto.randomUUID() };
    }
    try {
      const { message, turn_id, status } = await sendChat(content, sendAttempt.id, image);
      if (signal.aborted) return false;
      sendAttempt = undefined;
      merge(message);
      if (!turns.value.has(turn_id)) turns.value.set(turn_id, { turn_id, status, trigger_sequence: message.sequence_number });
      return true;
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
      return false;
    } finally {
      if (!signal.aborted) submitting.value = false;
    }
  }

  async function retry(turnId: string): Promise<void> {
    const signal = streamController.signal;
    try {
      const status = await retryChat(turnId);
      if (!signal.aborted) turns.value.set(turnId, status);
    } catch (caught) {
      if (!signal.aborted) error.value = errorText(caught);
    }
  }

  watch(() => workspace.scope?.userId, (userId) => {
    streamController.abort();
    streamController = new AbortController();
    audioQueue = Promise.resolve();
    queuedAudio.clear();
    cursor = 0;
    sendAttempt = undefined;
    history.value.clear();
    previews.value.clear();
    turns.value.clear();
    error.value = emotion.value = draft.value = "";
    loading.value = submitting.value = hasOlder.value = loadingOlder.value = false;
    if (userId) void open(streamController.signal);
  }, { immediate: true, flush: "sync" });

  return { messages, loading, error, emotion, expression, statusLine, draft, sending, typing, readingImage, hasOlder, loadingOlder, loadOlder, sendMessage, retry, getMessageAudio, subscribeToReplies };
});
