<script setup lang="ts">
import { onMounted, watch } from "vue";
import UpdateDialog from "@/components/updates/UpdateDialog.vue";
import { checkUpdate, updateState } from "@/services/updates";
import { activatePwaUpdate, pwaUpdateAvailable } from "@/services/pwaUpdate";
import { RouterView, useRoute, useRouter } from "vue-router";

import { useKeyboardInset } from "@/composables/useKeyboardInset";
import { useThemeStore } from "@/stores/theme";
import { useWorkspaceStore } from "@/stores/workspace";

const workspace = useWorkspaceStore();
const theme = useThemeStore();
useKeyboardInset();
onMounted(() => void checkUpdate());

watch(() => theme.id, (id) => { document.documentElement.dataset.theme = id; }, { immediate: true, flush: "sync" });
const route = useRoute();
const router = useRouter();

watch(() => workspace.phase, (phase) => {
  if (phase === "signed-out" && route.name !== "login") void router.replace({ name: "login" });
});
</script>

<template>
  <div style="height: 100%" :inert="updateState.visible && updateState.result?.status === 'required'">
    <RouterView />
  </div>
  <UpdateDialog />
  <div v-if="pwaUpdateAvailable" role="status" style="position: fixed; bottom: 80px; left: 12px; right: 12px; z-index: 1000; padding: 12px; background: white; color: #222; border-radius: 12px; box-shadow: 0 4px 16px #0003">
    网页应用有新版本。<button @click="activatePwaUpdate">刷新更新</button>
    <button @click="pwaUpdateAvailable = false">稍后</button>
  </div>
</template>
