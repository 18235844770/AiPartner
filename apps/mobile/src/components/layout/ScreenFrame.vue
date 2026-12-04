<script setup lang="ts">
import { computed } from "vue";

import { useThemeStore } from "@/stores/theme";
import { midnightAssets, type MidnightPage } from "@/themes/midnight";

import AmbientStars from "./AmbientStars.vue";

const theme = useThemeStore();
const props = withDefaults(
  defineProps<{
    scroll?: boolean;
    page?: MidnightPage;
  }>(),
  { scroll: false },
);
const background = computed(() => theme.midnight && props.page
  ? `url("${midnightAssets.backgrounds[props.page]}")` : undefined);
</script>

<template>
  <div class="frame" :class="{ scroll, 'chat-frame': page === 'chat' }" :style="{ backgroundImage: background }">
    <AmbientStars v-if="theme.midnight && page" :page="page" />
    <slot />
  </div>
</template>

<style scoped>
.frame {
  width: min(100%, var(--page-width));
  height: var(--app-viewport-height, 100vh);
  margin: 0 auto;
  position: relative;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--color-background);
  color: var(--color-text-primary);
  background-position: center;
  background-size: cover;
  isolation: isolate;
  container-type: size;
}

@supports (height: 100dvh) {
  .frame { height: var(--app-viewport-height, 100dvh); }
}

.scroll {
  display: block;
  overflow-x: hidden;
  overflow-y: auto;
}

.chat-frame {
  /* Mobile browsers can pan the visual viewport while focusing the input. */
  position: fixed;
  inset: var(--app-viewport-top, 0px) 0 auto;
  overflow: clip;
}
</style>
