<script setup lang="ts">
import { checkUpdate, downloadUpdate, installUpdate, loadHistory, updateState as state } from "@/services/updates";
</script>

<template>
  <Teleport to="body">
    <div v-if="state.visible" class="update-overlay" role="dialog" aria-modal="true" aria-label="版本更新">
      <section class="update-panel">
        <h2>{{ state.result?.status === 'required' ? '必须更新' : '版本更新' }}</h2>
        <p>当前版本 {{ state.version }}</p>
        <template v-if="state.result?.latest && state.result.status !== 'none'">
          <h3>新版本 {{ state.result.latest.version_name }}</h3>
          <p class="notes">{{ state.result.latest.release_notes }}</p>
          <progress v-if="state.busy || state.ready" :value="state.progress" max="100" />
          <p v-if="state.busy">{{ state.progress }}%</p>
          <button v-if="state.ready" @click="installUpdate">安装更新</button>
          <button v-else :disabled="state.busy" @click="downloadUpdate">下载更新</button>
        </template>
        <p role="status">{{ state.message }}</p>
        <button :disabled="state.busy" @click="checkUpdate(true)">重新检查</button>
        <button :disabled="state.busy" @click="loadHistory">历史版本</button>
        <div v-for="release in state.history" :key="release.version_code">
          <strong>{{ release.version_name }}</strong><p class="notes">{{ release.release_notes }}</p>
        </div>
        <button v-if="state.result?.status !== 'required'" :disabled="state.busy" @click="state.visible = false">稍后</button>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.update-overlay { position: fixed; inset: 0; z-index: 99999; background: #13101b99; display: grid; place-items: center; padding: 20px; }
.update-panel { width: min(100%, 420px); max-height: 85vh; overflow: auto; background: #fff; color: #222; padding: 24px; border-radius: 20px; display: grid; gap: 12px; }
.update-panel button { padding: 10px; border: 1px solid #c5bfd6; border-radius: 10px; background: #f6f4fb; color: #222; }
.notes { white-space: pre-wrap; overflow-wrap: anywhere; }
progress { width: 100%; }
</style>
