import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";

import {
  accountFetch, accountJson, authAction, bindAccount, restoreAccount,
  type AccountProfile, type Credentials, type ManagedCompanion,
} from "@/services/account";
import { ApiError, errorText } from "@/services/http";
import { revokePushBeforeLogout, syncRegisteredPush } from "@/services/notifications";
import { reportInstalledVersion } from "@/services/updates";

const voicePreferenceKey = "ai-companion.mobile.voice-enabled";

export const useWorkspaceStore = defineStore("workspace", () => {
  const phase = ref<"loading" | "signed-out" | "setup" | "ready" | "unavailable">("loading");
  const user = ref<AccountProfile | null>(null);
  const companion = ref<ManagedCompanion | null>(null);
  const error = ref("");
  const customizeAfterRegistration = ref(false);
  const voiceEnabled = ref(true);
  let controller = new AbortController();
  let restoreTask: Promise<void> | undefined;

  const scope = computed(() => phase.value === "ready" && user.value && companion.value
    ? { userId: user.value.id, companionId: companion.value.id } : null);
  const presence = computed(() => phase.value === "ready" ? "在线" : "连接中");

  watch(() => user.value?.id, (userId) => {
    voiceEnabled.value = true;
    if (!userId) return;
    try { voiceEnabled.value = localStorage.getItem(`${voicePreferenceKey}.${userId}`) !== "false"; }
    catch { /* The default applies when storage is unavailable. */ }
  }, { flush: "sync" });

  function setVoiceEnabled(enabled: boolean): void {
    const userId = user.value?.id;
    if (!userId) return;
    voiceEnabled.value = enabled;
    try { localStorage.setItem(`${voicePreferenceKey}.${userId}`, String(enabled)); }
    catch { /* Keep the preference for the current session. */ }
  }

  function reset(): void {
    controller.abort();
    controller = new AbortController();
    restoreTask = undefined;
    user.value = null;
    companion.value = null;
    customizeAfterRegistration.value = false;
    error.value = "";
    phase.value = "signed-out";
    try { localStorage.removeItem("ai-companion.mobile.workspace"); } catch { /* local storage may be disabled */ }
  }

  async function checkCompanion(): Promise<void> {
    const signal = controller.signal;
    const current = await accountJson<ManagedCompanion>("/companion/me");
    if (signal.aborted) return;
    error.value = "";
    companion.value = current;
    phase.value = current.initialization_status === "ready" ? "ready" : "setup";
  }

  async function loadSession(signal: AbortSignal, registered = false): Promise<void> {
    try {
      const profile = await restoreAccount(signal);
      if (signal.aborted) return;
      bindAccount(profile.id, signal, reset);
      user.value = profile;
      if (registered) sessionStorage.setItem("companion.registration-setup", profile.id);
      customizeAfterRegistration.value = sessionStorage.getItem("companion.registration-setup") === profile.id;
      await checkCompanion();
      if (!signal.aborted) void reportInstalledVersion().catch(() => console.warn("无法同步设备版本"));
      if (!signal.aborted) void syncRegisteredPush(profile.id).catch(() => {
        console.warn("无法同步设备推送订阅");
      });
    } catch (caught) {
      if (signal.aborted) return;
      if (caught instanceof ApiError && caught.status === 401) reset();
      else {
        error.value = errorText(caught);
        phase.value = "unavailable";
      }
    }
  }

  function ensure(): Promise<void> {
    if (phase.value !== "loading") return Promise.resolve();
    restoreTask ??= loadSession(controller.signal);
    return restoreTask;
  }

  async function retryConnection(): Promise<void> {
    phase.value = "loading";
    error.value = "";
    restoreTask = undefined;
    await ensure();
  }

  async function signIn(credentials: Credentials, confirmation?: string): Promise<void> {
    const signal = controller.signal;
    if (confirmation !== undefined) {
      const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
      await authAction("register", signal, { ...credentials, confirm_password: confirmation, timezone });
    }
    await authAction("login", signal, credentials);
    await loadSession(signal, confirmation !== undefined);
  }

  function finishRegistrationSetup(): void {
    sessionStorage.removeItem("companion.registration-setup");
    customizeAfterRegistration.value = false;
  }

  async function signOut(): Promise<void> {
    await revokePushBeforeLogout(user.value?.id);
    await accountFetch("/auth/logout", { method: "POST" });
    reset();
  }

  async function retrySetup(): Promise<void> {
    await accountFetch("/companion/me/retry", { method: "POST" });
    await checkCompanion();
  }

  async function saveCompanion(body: {
    name: string;
    description?: string;
    mbti_type?: string;
    persona_key?: string;
  }): Promise<void> {
    const signal = controller.signal;
    const updated = await accountJson<ManagedCompanion>("/companion/me", { method: "PATCH", body: JSON.stringify(body) });
    if (!signal.aborted) companion.value = updated;
  }

  async function deleteAccount(password: string): Promise<void> {
    await accountFetch("/user/me", { method: "DELETE", body: JSON.stringify({ password }) });
    reset();
  }

  return {
    phase, user, companion, error, presence, scope, ensure, signIn, signOut, checkCompanion,
    customizeAfterRegistration, finishRegistrationSetup, voiceEnabled, setVoiceEnabled,
    retryConnection, retrySetup, saveCompanion, deleteAccount,
  };
});
