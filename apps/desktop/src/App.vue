<script setup lang="ts">
import { defineAsyncComponent } from "vue";
import AccountWorkspace from "./components/AccountWorkspace.vue";

const LegacyWorkspace = defineAsyncComponent(() => import("./LegacyWorkspace.vue"));
const legacy = import.meta.env.VITE_COMPANION_DESKTOP_LEGACY === "1";
</script>

<template>
  <LegacyWorkspace v-if="legacy" />
  <AccountWorkspace v-else />
</template>
