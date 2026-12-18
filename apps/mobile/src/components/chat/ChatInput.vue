<script setup lang="ts">
import { computed, ref, watch } from "vue";

import { assets } from "@/assets/slices";
import AppIcon from "@/components/layout/AppIcon.vue";
import { prepareChatImage } from "@/domain/chat-image";
import { useThemeStore } from "@/stores/theme";
import { midnightAssets } from "@/themes/midnight";

const props = defineProps<{ send: (text: string, image?: File) => Promise<boolean> }>();

const draft = defineModel<string>({ required: true });
const theme = useThemeStore();
const submitting = ref(false);
const preparing = ref(false);
const picker = ref<HTMLInputElement>();
const image = ref<File>();
const preview = ref<string>();
const imageError = ref("");

const busy = computed(() => submitting.value || preparing.value);
const canSend = computed(() => !busy.value && Boolean(draft.value.trim() || image.value));

watch(image, (file, _, onCleanup) => {
  const url = file ? URL.createObjectURL(file) : undefined;
  preview.value = url;
  if (url) onCleanup(() => URL.revokeObjectURL(url));
});

async function pickImage(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file || busy.value) return;
  imageError.value = "";
  image.value = undefined;
  preparing.value = true;
  try {
    image.value = await prepareChatImage(file);
  } catch {
    imageError.value = "图片处理失败，请换一张图片或选择 8 MB 以内的图片";
  } finally {
    preparing.value = false;
  }
}

async function submit(): Promise<void> {
  if (!canSend.value) return;
  submitting.value = true;
  try {
    if (await props.send(draft.value.trim(), image.value)) image.value = undefined;
  } finally {
    submitting.value = false;
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    void submit();
  }
}
</script>

<template>
  <div class="compose-area" :class="{ midnight: theme.midnight }">
    <div v-if="preview" class="image-preview">
      <img :src="preview" alt="待发送图片" />
      <button type="button" :disabled="submitting" @click="image = undefined">移除图片</button>
    </div>
    <p v-if="preparing" class="image-progress" role="status">正在处理图片…</p>
    <p v-if="imageError" class="image-error" role="alert">{{ imageError }}</p>
    <form class="composer" @submit.prevent="submit">
    <input ref="picker" type="file" accept="image/jpeg,image/png,image/webp" hidden @change="pickImage" />
    <button class="tool" type="button" aria-label="选择图片" :disabled="busy" @click="picker?.click()">
      <AppIcon name="image" class="image-icon" />
    </button>
    <input
      v-model="draft"
      type="text"
      maxlength="8000"
      enterkeyhint="send"
      placeholder="输入消息..."
      aria-label="输入消息"
      @keydown="onKeydown"
    />
    <button class="send" type="submit" :disabled="!canSend" :aria-busy="submitting || undefined" :aria-label="submitting ? '正在发送' : '发送'">
      <img :src="theme.midnight ? midnightAssets.icons.send : assets.send" alt="" />
    </button>
    </form>
  </div>
</template>

<style scoped>
.compose-area { flex: none; position: relative; z-index: 10; }
.image-preview { display: flex; align-items: center; gap: 12px; padding: 8px 14px 0; }
.image-preview img { width: 56px; height: 56px; object-fit: cover; border-radius: 8px; }
.image-error { padding: 8px 14px 0; color: var(--color-danger); }
.image-progress { padding: 8px 14px 0; color: var(--color-text-primary); }

.composer {
  position: relative;
  z-index: 10;
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px calc(10px + env(safe-area-inset-bottom));
  background: linear-gradient(180deg, rgba(247, 246, 251, 0) 0%, #f7f6fb 28%);
}

.tool {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  flex: none;
}

.image-icon {
  width: 26px;
  height: 26px;
  color: var(--color-primary-deep);
}

input {
  width: 100%;
  min-width: 0;
  height: 46px;
  padding: 0 16px;
  border: 0;
  border-radius: var(--radius-round);
  outline: none;
  background: #f1eef6;
  font-size: 16px;
}

input::placeholder {
  color: var(--color-text-disabled);
}

input:focus {
  box-shadow: 0 0 0 1.5px var(--color-primary-light);
}

.send {
  width: 48px;
  height: 48px;
  flex: none;
  border-radius: 50%;
}

.send img {
  width: 48px;
  height: 48px;
  object-fit: contain;
}

.send:disabled {
  opacity: 0.45;
}

.send:active:not(:disabled) {
  transform: scale(0.96);
}

.midnight .composer, .midnight .image-preview, .midnight .image-error {
  box-shadow: inset 0 1px var(--theme-border);
  background: rgba(19, 7, 13, 0.91);
}
.midnight input { background: var(--theme-surface-raised); border: 1px solid var(--theme-border); }
.midnight .send { display: grid; place-items: center; background: var(--theme-surface-raised); }
.midnight .send img { width: 27px; height: 27px; }
</style>
