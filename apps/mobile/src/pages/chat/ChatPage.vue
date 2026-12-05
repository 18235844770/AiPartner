<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { assets } from "@/assets/slices";
import Avatar from "@/components/avatar/Avatar.vue";
import ChatInput from "@/components/chat/ChatInput.vue";
import ChatMessageList from "@/components/chat/ChatMessageList.vue";
import ScreenFrame from "@/components/layout/ScreenFrame.vue";
import { useChatPlayback } from "@/composables/useChatPlayback";
import { markPushOpened, notifyChatPresence } from "@/services/notifications";
import { useDialogueStore } from "@/stores/dialogue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useThemeStore } from "@/stores/theme";
import { midnightAssets, midnightState } from "@/themes/midnight";

const router = useRouter();
const route = useRoute();
const workspace = useWorkspaceStore();
const dialogue = useDialogueStore();
const { activeMessageId, failedMessageId, enqueue, replay, stop, unlock } = useChatPlayback(dialogue.getMessageAudio);
const unsubscribeFromReplies = dialogue.subscribeToReplies(enqueue);
onUnmounted(unsubscribeFromReplies);
function unlockVoice(): void {
  if (workspace.voiceEnabled) unlock();
}
watch(() => workspace.voiceEnabled, (enabled) => { if (!enabled) stop(); }, { flush: "sync" });
watch(() => workspace.scope?.userId, stop, { flush: "sync" });
const theme = useThemeStore();
const state = computed(() => dialogue.sending ? "curious" : midnightState(dialogue.emotion));
const scroller = ref<HTMLElement | null>(null);
let preservingScroll = false;

function scrollToEnd(): void {
  const element = scroller.value;
  if (!element || preservingScroll) return;
  element.scrollTop = element.scrollHeight;
}

async function revealLatest(): Promise<void> {
  await nextTick();
  const messageId = route.query.message;
  const element = scroller.value;
  if (element && typeof messageId === "string") {
    const target = element.querySelector(`[data-message-id="${CSS.escape(messageId)}"]`);
    if (target) {
      const message = target.getBoundingClientRect();
      const transcript = element.getBoundingClientRect();
      element.scrollTop += message.top - transcript.top + (message.height - element.clientHeight) / 2;
      return;
    }
  }
  scrollToEnd();
  requestAnimationFrame(() => scrollToEnd());
}

async function send(text: string, image?: File): Promise<boolean> {
  const originalDraft = dialogue.draft;
  scrollToEnd();
  const sent = await dialogue.sendMessage(text, image);
  if (sent && dialogue.draft === originalDraft) {
    dialogue.draft = "";
  }
  return sent;
}

watch(
  [() => dialogue.messages, () => dialogue.typing, () => dialogue.loading, () => theme.id],
  () => {
    const element = scroller.value;
    if (!element || preservingScroll) return;
    const remaining = element.scrollHeight - element.scrollTop - element.clientHeight;
    if (remaining < 48) void nextTick(scrollToEnd);
  },
);

let presenceTimer: number | undefined;
let transcriptObserver: ResizeObserver | undefined;
function reportPresence(): void {
  void notifyChatPresence(document.visibilityState === "visible").catch(() => {});
}
onMounted(() => {
  void revealLatest();
  const element = scroller.value;
  if (element && typeof ResizeObserver !== "undefined") {
    let previousHeight = element.clientHeight;
    transcriptObserver = new ResizeObserver(() => {
      const height = element.clientHeight;
      if (height === previousHeight) return;
      // Keep the latest messages visible only when the reader was already near the bottom.
      const wasNearEnd = element.scrollHeight - element.scrollTop - previousHeight < 48;
      previousHeight = height;
      if (wasNearEnd) scrollToEnd();
    });
    transcriptObserver.observe(element);
  }
  reportPresence();
  document.addEventListener("visibilitychange", reportPresence);
  presenceTimer = window.setInterval(() => {
    if (document.visibilityState === "visible") reportPresence();
  }, 20_000);
});
onUnmounted(() => {
  transcriptObserver?.disconnect();
  window.clearInterval(presenceTimer);
  document.removeEventListener("visibilitychange", reportPresence);
  void notifyChatPresence(false).catch(() => {});
});

watch(() => route.query.notification, (id) => {
  if (typeof id === "string") {
    void markPushOpened(id).catch(() => {});
    void revealLatest();
  }
}, { immediate: true });

watch(() => dialogue.loading, (loading) => {
  if (!loading) void revealLatest();
});

async function loadOlder(): Promise<void> {
  const element = scroller.value;
  if (!element || preservingScroll) return;
  const previousHeight = element.scrollHeight;
  const previousPosition = element.scrollTop;
  preservingScroll = true;
  try {
    await dialogue.loadOlder();
    await nextTick();
    element.scrollTop = previousPosition + element.scrollHeight - previousHeight;
  } finally {
    preservingScroll = false;
  }
}

</script>

<template>
  <ScreenFrame page="chat">
    <section class="chat" :class="{ midnight: theme.midnight }" @click.capture="unlockVoice" @keydown.capture="unlockVoice">
      <img v-if="!theme.midnight" class="wash left" :src="assets.lavenderBlob" alt="" />
      <img v-if="!theme.midnight" class="wash right" :src="assets.mintBlob" alt="" />

      <header>
        <div class="back-group">
          <button class="nav back" type="button" aria-label="返回" @click="router.push('/home')">
            <img :src="theme.midnight ? midnightAssets.icons.back : assets.back" alt="" />
          </button>
          <h1>{{ workspace.companion?.name ?? "遇见" }}</h1>
        </div>
        <div class="avatar-stack">
          <div class="avatar-wrap">
            <img v-if="!theme.midnight" class="rays" :src="assets.raysPurple" alt="" />
            <Avatar :expression="dialogue.expression" :width="54.84375" :motion="false"
              :midnight-state="theme.midnight ? state : undefined" :class="{ thinking: theme.midnight && dialogue.sending }" />
          </div>
          <p class="presence" role="status">
            <i class="dot" />
            <span>{{ dialogue.readingImage ? "正在看你发来的图片" : dialogue.sending ? "正在回复" : workspace.presence }}</span>
          </p>
        </div>
        <button class="nav more" type="button" aria-label="更多操作" @click="router.push('/settings/chat')">
          <img :src="theme.midnight ? midnightAssets.icons.more : assets.moreAction" alt="" />
        </button>
      </header>

      <div ref="scroller" class="transcript">
        <p v-if="dialogue.loading" class="state">正在读取对话</p>
        <template v-else>
          <button v-if="dialogue.hasOlder" class="state older" type="button" :disabled="dialogue.loadingOlder" @click="loadOlder">加载较早消息</button>
          <ChatMessageList :messages="dialogue.messages" :typing="dialogue.typing" :voice-enabled="workspace.voiceEnabled"
            :active-audio-id="activeMessageId" :failed-audio-id="failedMessageId" @retry="dialogue.retry" @replay="replay" />
        </template>
      </div>
      <p v-if="dialogue.error" class="error">{{ dialogue.error }}</p>
      <ChatInput v-model="dialogue.draft" :send="send" />
    </section>
  </ScreenFrame>
</template>

<style scoped>
.chat {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: clip;
  background: #fbfbfe;
}

.wash {
  position: absolute;
  height: auto;
  pointer-events: none;
  opacity: 0.55;
}

.left {
  width: 180px;
  left: -70px;
  top: -20px;
}

.right {
  width: 140px;
  right: -50px;
  top: 80px;
}

header {
  position: relative;
  z-index: 1;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center;
  gap: 4px;
  padding: calc(var(--app-safe-area-top) + 8px) 8px 8px;
}

.nav {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
}

.back-group {
  display: flex;
  align-items: center;
  gap: 2px;
}

.back { flex: none; }

.more {
  justify-self: end;
}

.nav img {
  width: 28px;
  height: 28px;
  object-fit: contain;
}

.avatar-stack {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}

.avatar-wrap {
  position: relative;
  width: fit-content;
  aspect-ratio: 1;
}

.avatar-wrap :deep(.avatar) { max-width: 100%; }

.rays {
  position: absolute;
  width: 20px;
  right: -6px;
  top: -4px;
  pointer-events: none;
}

h1 {
  font-size: 17px;
  font-weight: 700;
}

h1,
.presence span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.presence {
  display: flex;
  align-items: center;
  max-width: min(112px, 35vw);
  gap: 3px;
  color: var(--color-text-secondary);
  font-size: var(--font-size-xs);
}

.dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-online);
}

.transcript {
  --transcript-scroll-thumb: #7b55f580;
  --transcript-scroll-active: var(--color-primary);
  position: relative;
  z-index: 1;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior-y: contain;
  padding: 12px 16px 8px;
}

@media (forced-colors: none) {
  @supports selector(::-webkit-scrollbar) {
    .transcript::-webkit-scrollbar { width: 8px; }
    .transcript::-webkit-scrollbar-track { background: transparent; }
    .transcript::-webkit-scrollbar-button { display: none; }
    .transcript::-webkit-scrollbar-thumb {
      border: 2px solid transparent;
      border-radius: 8px;
      background: var(--transcript-scroll-thumb) padding-box;
    }
    .transcript::-webkit-scrollbar-thumb:hover,
    .transcript::-webkit-scrollbar-thumb:active {
      background-color: var(--transcript-scroll-active);
    }
  }

  @supports not selector(::-webkit-scrollbar) {
    .transcript {
      scrollbar-width: thin;
      scrollbar-color: var(--transcript-scroll-thumb) transparent;
    }
  }
}

.state,
.error {
  position: relative;
  z-index: 1;
  margin: 0 16px 8px;
  color: var(--color-text-secondary);
  font-size: var(--font-size-sm);
  text-align: center;
}

.error {
  color: var(--color-danger);
}

.chat.midnight { background: transparent; }
.midnight header {
  box-shadow: inset 0 -1px var(--theme-border);
  background: linear-gradient(transparent, rgba(25, 7, 15, 0.8));
}
.midnight .avatar-wrap :deep(.avatar) {
  padding: 3px;
  border: 1px solid var(--theme-border);
  border-radius: 50%;
  background: radial-gradient(circle at 45% 30%, #411622, var(--theme-bg));
}
.midnight h1 { font-family: var(--theme-heading-font); }
.midnight .thinking { filter: drop-shadow(0 0 7px var(--theme-accent)); }
.midnight header, .midnight .transcript, .midnight .error { z-index: 10; }
.midnight .transcript {
  --transcript-scroll-thumb: #f04a7c80;
  --transcript-scroll-active: var(--theme-accent);
}

@container (max-height: 480px) {
  .chat header { padding-bottom: 4px; }
  .chat .avatar-wrap { width: 33.75px; }
}
</style>
