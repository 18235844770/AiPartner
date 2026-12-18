<script setup lang="ts">
import { useThemeStore } from "@/stores/theme";
import type { MessageRole } from "@/types/chat";

const theme = useThemeStore();

defineProps<{
  role: MessageRole;
  text: string;
  imageUrl?: string;
  grouped: boolean;
}>();
</script>

<template>
  <div class="row" :class="[role, { grouped, midnight: theme.midnight }]">
    <a v-if="imageUrl" class="image-link" :href="imageUrl" target="_blank" rel="noopener" aria-label="查看图片">
      <img class="chat-image" :src="imageUrl" alt="已分享的图片" loading="lazy" />
    </a>
    <div v-if="text.trim() || $slots.action" class="bubble" :class="{ 'with-action': $slots.action }">
      <div class="bubble-content">
        <p v-if="text">{{ text }}</p>
      </div>
      <div v-if="$slots.action" class="bubble-action">
        <slot name="action" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 100%;
  margin-top: 14px;
}

.user {
  align-items: flex-end;
}

.companion {
  align-items: flex-start;
}

.bubble {
  max-width: 82%;
  padding: 12px 16px;
  border-radius: 18px;
  font-size: 15px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.bubble.with-action {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  column-gap: 4px;
  padding: 2px 6px 2px 16px;
}

.with-action .bubble-content {
  padding-block: 10px;
}

.bubble-action {
  align-self: end;
}

.image-link {
  max-width: min(82%, 220px);
}

.chat-image {
  display: block;
  max-width: 100%;
  max-height: 260px;
  border-radius: 8px;
}

.user .bubble {
  background: var(--color-user-bubble);
  color: #3a315c;
  border-bottom-right-radius: 8px;
}

.companion .bubble {
  background: var(--color-companion-bubble);
  color: var(--color-text-primary);
  border-bottom-left-radius: 8px;
}

.grouped {
  margin-top: 6px;
}

.midnight .bubble { box-shadow: inset 0 0 0 1px var(--theme-border); }
.midnight.user .bubble { color: #fff3ed; }
</style>
