<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

import { useThemeStore } from "@/stores/theme";
import AppIcon from "./AppIcon.vue";

const tabs = [
  { id: "chat", label: "聊天", to: "/home" },
  { id: "voice", label: "语音", to: "/voice" },
  { id: "more", label: "更多", to: "/settings" },
] as const;

const theme = useThemeStore();
const route = useRoute();

const active = computed(() => {
  if (route.path === "/home" || route.path === "/chat") return "chat";
  if (route.path === "/voice") return "voice";
  if (route.path === "/settings" || route.path.startsWith("/settings/")) return "more";
  return null;
});

</script>

<template>
  <nav class="tabbar" :class="{ midnight: theme.midnight }" aria-label="主要功能">
    <RouterLink
      v-for="tab in tabs"
      :key="tab.id"
      :to="tab.to"
      class="tab"
      :class="{ active: active === tab.id }"
      :aria-current="active === tab.id ? 'page' : undefined"
    >
      <AppIcon :name="tab.id" class="tab-icon" />
      <span>{{ tab.label }}</span>
    </RouterLink>
  </nav>
</template>

<style scoped>
.tabbar {
  position: absolute;
  left: 16px;
  right: 16px;
  bottom: calc(14px + env(safe-area-inset-bottom));
  z-index: 20;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  height: 78px;
  padding: 8px 6px;
  border-radius: 28px;
  background: var(--color-surface);
  box-shadow: var(--shadow-float);
}

.tab {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  min-height: 44px;
  color: var(--color-text-secondary);
  font-size: var(--font-size-xs);
  text-decoration: none;
}

.tab-icon {
  width: 32px;
  height: 32px;
  padding: 3px;
}

.tab.active {
  color: var(--color-primary);
  font-weight: 600;
}

.tab:active {
  transform: scale(0.98);
}

.midnight {
  background: linear-gradient(180deg, rgba(26, 10, 17, 0.96), var(--theme-bg));
  box-shadow: inset 0 0 0 1px var(--theme-border), var(--shadow-float);
}

.midnight .tab { position: relative; }
.midnight .active { color: var(--theme-accent); }
.midnight .active::after {
  content: "";
  position: absolute;
  bottom: 0;
  width: 32px;
  height: 2px;
  border-radius: 2px;
  background: var(--theme-accent);
  box-shadow: 0 0 10px 2px var(--theme-glow);
}
</style>
