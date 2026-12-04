import { Capacitor } from "@capacitor/core";
import { PushNotifications } from "@capacitor/push-notifications";
import type { Router } from "vue-router";

import { accountFetch, accountJson } from "./account";
import { ApiError } from "./http";

export interface Device {
  device_id: string;
  device_name: string | null;
  platform: string;
  push_provider: string | null;
  push_enabled: boolean;
}

export interface Preferences {
  push_enabled: boolean;
  companion_message_enabled: boolean;
  system_enabled: boolean;
  quiet_hours_enabled: boolean;
  quiet_start: string | null;
  quiet_end: string | null;
  timezone: string;
}

interface PushConfiguration {
  web_push_public_key: string | null;
  fcm_enabled: boolean;
}

const installationKey = "companion.push.device";
const ownerKey = "companion.push.owner";
const android = Capacitor.getPlatform() === "android";
const UUID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export function currentPushDevice(): string | null {
  return localStorage.getItem(installationKey);
}

export function pushAvailable(): boolean {
  return android ? Capacitor.isPluginAvailable("PushNotifications")
    : isSecureContext && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

function path(id: string): string {
  return `/devices/${encodeURIComponent(id)}`;
}

async function browserRegistration(): Promise<ServiceWorkerRegistration> {
  const registration = await navigator.serviceWorker.getRegistration(import.meta.env.BASE_URL);
  if (!registration?.active) throw new Error("网页应用正在更新，请刷新后重试。");
  return registration;
}

async function webSubscription(publicKey: string, replace = false): Promise<PushSubscription> {
  const manager = (await browserRegistration()).pushManager;
  const current = await manager.getSubscription();
  if (current) {
    const applicationKey = current.options.applicationServerKey;
    const encoded = applicationKey
      ? btoa(String.fromCharCode(...new Uint8Array(applicationKey))).replace(/=+$/, "").replaceAll("+", "-").replaceAll("/", "_")
      : null;
    if (!replace && encoded === publicKey.replace(/=+$/, "")) return current;
    await current.unsubscribe();
  }
  return manager.subscribe({ userVisibleOnly: true, applicationServerKey: publicKey });
}

async function androidToken(): Promise<string> {
  const token = new Promise<string>((resolve, reject) => {
    const timeout = window.setTimeout(() => reject(new Error("获取 Android 推送令牌超时，请确认已配置 Firebase。")), 10_000);
    void Promise.all([
      PushNotifications.addListener("registration", ({ value }) => { clearTimeout(timeout); resolve(value); }),
      PushNotifications.addListener("registrationError", () => {
        clearTimeout(timeout);
        reject(new Error("Android 推送注册失败。"));
      }),
    ]).then(async (listeners) => {
      try {
        await PushNotifications.register();
        await token;
      } finally {
        await Promise.all(listeners.map((item) => item.remove()));
      }
    }).catch((error) => { clearTimeout(timeout); reject(error); });
  });
  return token;
}

export async function enablePush(userId: string): Promise<void> {
  if (!pushAvailable()) throw new Error("当前设备不支持通知。");
  // Start the permission prompt directly in the click handler, before waiting for an API response.
  const permission = android
    ? (await PushNotifications.requestPermissions()).receive
    : await Notification.requestPermission();
  if (permission !== "granted") throw new Error("请在设备设置中允许通知。");
  const config = await accountJson<PushConfiguration>("/notifications/push-config");
  if (android ? !config.fcm_enabled : !config.web_push_public_key) throw new Error("服务端尚未启用此推送渠道。");
  const id = currentPushDevice() ?? crypto.randomUUID();
  await accountFetch("/devices/register", {
    method: "POST", body: JSON.stringify({ device_id: id, platform: android ? "android" : "web" }),
  });
  localStorage.setItem(installationKey, id);
  let body;
  if (android) {
    body = { provider: "fcm", token: await androidToken(), permission };
  } else {
    const subscription = await webSubscription(config.web_push_public_key!);
    body = { provider: "web_push", subscription: subscription.toJSON(), permission };
  }
  await accountFetch(`${path(id)}/push-subscription`, { method: "PUT", body: JSON.stringify(body) });
  localStorage.setItem(ownerKey, userId);
}

export async function revokePush(id: string): Promise<void> {
  try {
    await accountFetch(path(id), { method: "DELETE" });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  }
  if (id === currentPushDevice()) {
    localStorage.removeItem(ownerKey);
    localStorage.removeItem(installationKey);
    if (android && pushAvailable()) await PushNotifications.unregister();
    if (!android && pushAvailable()) {
      const registration = await navigator.serviceWorker.getRegistration(import.meta.env.BASE_URL);
      const subscription = await registration?.pushManager.getSubscription();
      await subscription?.unsubscribe();
    }
  }
}

export async function revokePushBeforeLogout(userId: string | undefined): Promise<void> {
  const id = currentPushDevice();
  if (id && userId && localStorage.getItem(ownerKey) === userId) await revokePush(id);
}

export async function syncRegisteredPush(userId: string): Promise<void> {
  const id = currentPushDevice();
  if (!id || localStorage.getItem(ownerKey) !== userId || !pushAvailable()) return;
  const permission = android ? (await PushNotifications.checkPermissions()).receive : Notification.permission;
  if (permission !== "granted") {
    await accountFetch(path(id), {
      method: "PATCH", body: JSON.stringify({ notification_permission: permission === "denied" ? "denied" : "default" }),
    });
    return;
  }
  if (android) {
    if (!(await accountJson<PushConfiguration>("/notifications/push-config")).fcm_enabled) return;
    await accountFetch(`${path(id)}/push-subscription`, {
      method: "PUT", body: JSON.stringify({ provider: "fcm", token: await androidToken(), permission }),
    });
  } else {
    const config = await accountJson<PushConfiguration>("/notifications/push-config");
    if (!config.web_push_public_key) return;
    const device = (await listPushDevices()).find((entry) => entry.device_id === id);
    if (!device) return;
    const subscription = await webSubscription(config.web_push_public_key, device.push_provider === null);
    await accountFetch(`${path(id)}/push-subscription`, {
      method: "PUT", body: JSON.stringify({ provider: "web_push", subscription: subscription.toJSON(), permission }),
    });
  }
}

export function installNotificationNavigation(router: Router): void {
  if (!android || !pushAvailable()) return;
  void PushNotifications.addListener("pushNotificationActionPerformed", ({ notification }) => {
    const { notification_id, message_id } = notification.data ?? {};
    if (typeof notification_id !== "string" || !UUID.test(notification_id)) return;
    void router.push({ path: "/chat", query: {
      notification: notification_id,
      message: typeof message_id === "string" && UUID.test(message_id) ? message_id : undefined,
    } });
  }).catch(() => console.warn("无法接收 Android 通知点击事件"));
}

export function listPushDevices(): Promise<Device[]> {
  return accountJson<Device[]>("/devices");
}

export function getPreferences(): Promise<Preferences> {
  return accountJson<Preferences>("/notification-preferences");
}

export function updatePreferences(patch: Partial<Preferences>): Promise<Preferences> {
  return accountJson<Preferences>("/notification-preferences", { method: "PATCH", body: JSON.stringify(patch) });
}

export async function sendTestNotification(id: string): Promise<void> {
  await accountFetch("/notifications/test", { method: "POST", body: JSON.stringify({ device_id: id }) });
}

export async function notifyChatPresence(active: boolean): Promise<void> {
  const id = currentPushDevice();
  if (!id || !localStorage.getItem(ownerKey)) return;
  await accountFetch(`${path(id)}/chat-presence`, {
    method: "PUT", keepalive: !active, body: JSON.stringify({ active }),
  });
}

export async function markPushOpened(id: string): Promise<void> {
  if (UUID.test(id)) await accountFetch(`/notifications/${id}/read`, { method: "POST" });
}
