<script setup lang="ts">
import { onMounted, ref } from "vue";

import AppButton from "@/components/common/AppButton.vue";
import SettingsDetail from "@/components/layout/SettingsDetail.vue";
import { errorText } from "@/services/http";
import {
  currentPushDevice, enablePush, getPreferences, listPushDevices, pushAvailable, revokePush,
  sendTestNotification, updatePreferences, type Device, type Preferences,
} from "@/services/notifications";
import { useWorkspaceStore } from "@/stores/workspace";

const workspace = useWorkspaceStore();
const preferences = ref<Preferences | null>(null);
const devices = ref<Device[]>([]);
const currentDevice = ref<string | null>(null);
const busy = ref(false);
const feedback = ref("");
const failure = ref("");
const supported = pushAvailable();

async function refresh(): Promise<void> {
  [preferences.value, devices.value] = await Promise.all([getPreferences(), listPushDevices()]);
  currentDevice.value = currentPushDevice();
}

async function act(operation: () => Promise<void>): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  feedback.value = "";
  failure.value = "";
  try { await operation(); }
  catch (error) { failure.value = errorText(error); }
  finally { busy.value = false; }
}

async function enable(): Promise<void> {
  if (!workspace.user) return;
  await enablePush(workspace.user.id);
  preferences.value = await updatePreferences({ push_enabled: true });
  await refresh();
  feedback.value = "当前设备已开启通知。";
}

async function save(event: Event): Promise<void> {
  const form = new FormData(event.currentTarget as HTMLFormElement);
  preferences.value = await updatePreferences({
    push_enabled: form.has("push_enabled"),
    companion_message_enabled: form.has("companion_message_enabled"),
    system_enabled: form.has("system_enabled"),
    quiet_hours_enabled: form.has("quiet_hours_enabled"),
    quiet_start: String(form.get("quiet_start") || "") || null,
    quiet_end: String(form.get("quiet_end") || "") || null,
  });
  feedback.value = "已保存通知偏好。";
}

async function testPush(): Promise<void> {
  if (!currentDevice.value) return;
  await sendTestNotification(currentDevice.value);
  feedback.value = "测试通知已加入发送队列。";
}

onMounted(() => void act(refresh));
</script>

<template>
  <SettingsDetail title="通知设置">
    <section class="panel panel-body stack">
      <p v-if="!supported" class="hint">当前环境无法启用推送。iPhone 或 iPad 请从主屏幕打开应用。</p>
      <AppButton v-if="supported" :disabled="busy" @click="act(enable)">开启此设备的通知</AppButton>
      <AppButton
        v-if="devices.some((device) => device.device_id === currentDevice && device.push_enabled)"
        variant="secondary" :disabled="busy" @click="act(testPush)"
      >发送测试通知</AppButton>
      <p v-if="failure" class="page-error" role="alert">{{ failure }}</p>
      <p v-if="feedback" class="hint" role="status">{{ feedback }}</p>
    </section>

    <form v-if="preferences" class="panel panel-body stack" @submit.prevent="act(() => save($event))">
      <fieldset :disabled="busy" class="stack notification-options">
        <label><input name="push_enabled" type="checkbox" :checked="preferences.push_enabled"> 允许通知</label>
        <label><input name="companion_message_enabled" type="checkbox" :checked="preferences.companion_message_enabled"> 陪伴者消息</label>
        <label><input name="system_enabled" type="checkbox" :checked="preferences.system_enabled"> 系统通知</label>
        <label><input name="quiet_hours_enabled" type="checkbox" :checked="preferences.quiet_hours_enabled"> 免打扰</label>
        <div class="quiet-hours">
          <label>开始时间 <input name="quiet_start" type="time" :value="preferences.quiet_start ?? ''"></label>
          <label>结束时间 <input name="quiet_end" type="time" :value="preferences.quiet_end ?? ''"></label>
        </div>
        <p class="hint">{{ preferences.timezone }}</p>
      </fieldset>
      <AppButton type="submit" :disabled="busy">保存通知偏好</AppButton>
    </form>

    <section v-if="devices.length" class="panel panel-body stack">
      <h2>已注册设备</h2>
      <div v-for="device in devices" :key="device.device_id" class="notification-device">
        <span>{{ device.device_name || (device.platform === "android" ? "Android 设备" : "浏览器") }}
          <span v-if="device.device_id === currentDevice"> · 当前设备</span>
          <span class="hint"> · {{ device.push_enabled ? "通知已开启" : "通知已关闭" }}</span>
        </span>
        <AppButton variant="secondary" :disabled="busy" @click="act(async () => {
          await revokePush(device.device_id);
          await refresh();
        })">注销</AppButton>
      </div>
    </section>
  </SettingsDetail>
</template>

<style scoped>
.notification-options {
  border: 0;
  padding: 0;
  margin: 0;
}
.quiet-hours,
.notification-device {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.notification-device {
  justify-content: space-between;
}
</style>
