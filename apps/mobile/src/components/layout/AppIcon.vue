<script setup lang="ts">
defineProps<{
  name: "settings" | "chat" | "voice" | "more" | "moon" | "heart" | "rays" | "curve";
}>();
</script>

<template>
  <svg
    width="24"
    height="24"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <template v-if="name === 'settings'">
      <path d="M10 3h4l.7 2.7 1.3.8 2.7-.8 2 3.5-2 1.9v1.8l2 1.9-2 3.5-2.7-.8-1.3.8L14 21h-4l-.7-2.7-1.3-.8-2.7.8-2-3.5 2-1.9v-1.8l-2-1.9 2-3.5 2.7.8 1.3-.8L10 3Z" />
      <circle cx="12" cy="12" r="3" />
    </template>
    <template v-else-if="name === 'chat'">
      <path d="M21 11.5c0 4.2-4 7.5-9 7.5-1 0-2-.1-2.9-.4L4 21l1.3-4.7A6.8 6.8 0 0 1 3 11.5C3 7.3 7 4 12 4s9 3.3 9 7.5Z" />
      <path d="M8 11.5h.01m4 0h.01m4 0h.01" stroke-width="2" />
    </template>
    <template v-else-if="name === 'voice'">
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5.5 10.5v.5a6.5 6.5 0 0 0 13 0v-.5M12 17.5V21m-3 0h6" />
    </template>
    <template v-else-if="name === 'more'">
      <rect x="4" y="4" width="6" height="6" rx="1.7" />
      <rect x="14" y="4" width="6" height="6" rx="1.7" />
      <rect x="4" y="14" width="6" height="6" rx="1.7" />
      <rect x="14" y="14" width="6" height="6" rx="1.7" />
    </template>
    <path v-else-if="name === 'moon'" d="M21 14.3A9 9 0 0 1 9.7 3 9 9 0 1 0 21 14.3Z" fill="currentColor" stroke="none" />
    <path v-else-if="name === 'heart'" d="M12 20S3 15 3 8.9a4.7 4.7 0 0 1 9-1.9 4.7 4.7 0 0 1 9 1.9C21 15 12 20 12 20Z" fill="currentColor" stroke="none" />
    <path v-else-if="name === 'rays'" d="M4.5 4v8m9-6-3.3 7.5M20 12l-6 4.5" stroke-width="2.6" />
    <path v-else-if="name === 'curve'" d="M3 15c4-5 9-8 16-8m-11 8c3-2 6.5-2.7 10-2" stroke-width="2.2" />
  </svg>
</template>
