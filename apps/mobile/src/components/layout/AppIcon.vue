<script setup lang="ts">
defineProps<{
  name:
    | "settings" | "chat" | "voice" | "more" | "moon" | "heart" | "rays" | "curve"
    | "profile" | "palette" | "chat-settings" | "bell" | "shield" | "info" | "headset"
    | "chevron" | "image";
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
    <template v-else-if="name === 'profile'">
      <circle cx="12" cy="7.5" r="3.3" />
      <path d="M4.5 20v-1.5a5 5 0 0 1 5-5h5a5 5 0 0 1 5 5V20Z" />
    </template>
    <template v-else-if="name === 'palette'">
      <path d="M12 3a9 9 0 1 0 0 18h1.2a2.2 2.2 0 0 0 1.7-3.6 1.5 1.5 0 0 1 1.2-2.4h1.4A3.5 3.5 0 0 0 21 11.5C21 6.8 17 3 12 3Z" />
      <path d="M7 11h.01M10 7.5h.01m4.5.5h.01m3 3.5h.01" stroke-width="2.2" />
    </template>
    <template v-else-if="name === 'chat-settings'">
      <path d="M8 18l-4 3v-5a4 4 0 0 1-1-2.6V8a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4v6a4 4 0 0 1-4 4Z" />
      <path d="M7 9.5h4m3 0h3m-10 4h7m3 0h.01m-5-5.5v3m3 1v3" />
    </template>
    <path v-else-if="name === 'bell'" d="M6 10a6 6 0 0 1 12 0c0 4.4 1.3 5 2 6H4c.7-1 2-1.6 2-6Zm4 9a2.1 2.1 0 0 0 4 0" />
    <template v-else-if="name === 'shield'">
      <path d="M12 3 20 6v5c0 4.8-3.1 8.1-8 10-4.9-1.9-8-5.2-8-10V6l8-3Z" />
      <path d="m8.8 12 2.2 2.2 4.2-4.4" />
    </template>
    <template v-else-if="name === 'info'">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5m0-8h.01" />
    </template>
    <template v-else-if="name === 'headset'">
      <path d="M4 13v-2a8 8 0 0 1 16 0v2m0 4a4 4 0 0 1-4 4h-3" />
      <rect x="3" y="11.5" width="4" height="6" rx="2" />
      <rect x="17" y="11.5" width="4" height="6" rx="2" />
    </template>
    <path v-else-if="name === 'chevron'" d="m9 6 6 6-6 6" />
    <template v-else-if="name === 'image'">
      <rect x="3" y="3" width="18" height="18" rx="3.5" />
      <circle cx="8.5" cy="8.5" r="1.6" />
      <path d="m3.5 16.5 4-3.5a1.5 1.5 0 0 1 2 0l2 1.8 3.4-3.6a1.5 1.5 0 0 1 2.2 0L21 15.5" />
    </template>
  </svg>
</template>
