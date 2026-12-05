<script setup lang="ts">
import { computed } from "vue";

import ChatMessage from "@/components/chat/ChatMessage.vue";
import { messageTimeLabel } from "@/domain/message-time";
import type { ChatMessageItem } from "@/types/chat";

const props = defineProps<{
  messages: ChatMessageItem[];
  typing: boolean;
  voiceEnabled: boolean;
  activeAudioId?: string;
  failedAudioId?: string;
}>();
const emit = defineEmits<{ retry: [turnId: string]; replay: [messageId: string] }>();

const visible = computed(() =>
  props.messages.filter((message) => {
    if (!message.text.trim() && (message.status === "generating" || message.status === "failed")) {
      return false;
    }
    return message.role === "user" || message.text.trim().length > 0;
  }),
);

const rows = computed(() => {
  const now = new Date();
  return visible.value.map((message, index, messages) => {
    const previous = messages[index - 1];
    const timeLabel = messageTimeLabel(message.createdAt, previous?.createdAt, now);
    return { message, timeLabel, grouped: !timeLabel && previous?.role === message.role };
  });
});
</script>

<template>
  <div class="list">
    <template v-for="{ message, timeLabel, grouped } in rows" :key="message.id">
      <time v-if="timeLabel" class="message-time" :datetime="message.createdAt">{{ timeLabel }}</time>
      <ChatMessage :data-message-id="message.id" :role="message.role" :text="message.text"
        :image-url="message.imageUrl" :grouped="grouped">
        <template v-if="voiceEnabled && message.role === 'companion' && message.status === 'completed'" #action>
          <button class="replay" type="button" @click="emit('replay', message.id)">
            {{ activeAudioId === message.id ? "停止" : "重听" }}
          </button>
        </template>
      </ChatMessage>
      <small v-if="voiceEnabled && failedAudioId === message.id" class="audio-error" role="status">语音播放失败，可重试</small>
      <button v-if="message.retryTurnId" class="retry" type="button" @click="emit('retry', message.retryTurnId)">回复失败，重试</button>
    </template>
    <div v-if="typing" class="typing" aria-label="对方正在输入">
      <span />
      <span />
      <span />
    </div>
    <p v-if="visible.length === 0 && !typing" class="empty">说点什么吧</p>
  </div>
</template>

<style scoped>
.list {
  display: flex;
  flex-direction: column;
}

.message-time {
  align-self: center;
  margin-top: 16px;
  color: var(--color-text-secondary);
  font-size: var(--font-size-sm);
}

.retry {
  align-self: flex-end;
  min-height: var(--chat-retry-height, 36px);
  color: var(--color-primary-deep);
  font-size: var(--font-size-sm);
}

.audio-error {
  color: var(--color-text-secondary);
}

.replay {
  min-width: 44px;
  min-height: 44px;
  color: var(--color-primary-deep);
  font-size: var(--font-size-sm);
}

.typing {
  display: flex;
  align-items: center;
  gap: 5px;
  width: fit-content;
  margin-top: 14px;
  padding: 14px 16px;
  border-radius: 18px;
  border-bottom-left-radius: 8px;
  background: var(--color-companion-bubble);
}

.typing span {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--typing-dot, #b7a6ef);
  animation: typing-bounce 1.1s infinite ease-in-out;
}

.typing span:nth-child(2) {
  animation-delay: 0.15s;
}

.typing span:nth-child(3) {
  animation-delay: 0.3s;
}

.empty {
  margin: auto;
  color: var(--color-text-secondary);
  font-size: var(--font-size-sm);
}

@media (prefers-reduced-motion: reduce) {
  .typing span { animation: none; }
}
</style>
