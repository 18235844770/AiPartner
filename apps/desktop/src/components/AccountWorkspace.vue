<script setup lang="ts">
import { onMounted, onScopeDispose, ref } from "vue";
import { accountFetch, accountJson, authAction, bindAccount, restoreAccount, type AccountProfile, type ManagedCompanion } from "../../../mobile/src/services/account";
import { ApiError, errorText } from "../../../mobile/src/services/http";
import ChatPanel from "./ChatPanel.vue";
import DebugPanel from "./DebugPanel.vue";
import StatusPanel from "./StatusPanel.vue";
import { useServiceStatus } from "../composables/useServiceStatus";

const { service, health, error: serviceError } = useServiceStatus(true);
const view = ref<"chat" | "persona" | "state" | "memory" | "decisions" | "models" | "status">("chat");
const user = ref<AccountProfile | null>(null);
const companion = ref<ManagedCompanion | null>(null);
const phase = ref<"loading" | "signed-out" | "setup" | "ready" | "unavailable">("loading");
const username = ref("");
const password = ref("");
const error = ref("");
const busy = ref(false);
let controller = new AbortController();

function reset(): void {
  controller.abort();
  controller = new AbortController();
  user.value = companion.value = null;
  password.value = "";
  error.value = "";
  view.value = "chat";
  phase.value = "signed-out";
}

async function load(): Promise<void> {
  const signal = controller.signal;
  try {
    const profile = await restoreAccount(signal);
    if (signal.aborted) return;
    if (user.value?.id !== profile.id) {
      companion.value = null;
      view.value = "chat";
    }
    bindAccount(profile.id, signal, reset);
    user.value = profile;
    const partner = await accountJson<ManagedCompanion>("/companion/me");
    if (signal.aborted) return;
    companion.value = partner;
    phase.value = partner.initialization_status === "ready" ? "ready" : "setup";
  } catch (caught) {
    if (signal.aborted) return;
    if (caught instanceof ApiError && caught.status === 401 && caught.code !== "http_error") reset();
    else {
      if (caught instanceof ApiError && caught.status === 404 && caught.code === "http_error") {
        error.value = "当前服务未开放账号接口。请将 COMPANION_ACCOUNT_URL 指向移动端使用的账号服务。";
      } else if (caught instanceof ApiError && caught.status === 401 && caught.code === "http_error") {
        error.value = "账号网关需要邀请凭据。请检查桌面代理的网关配置。";
      } else {
        error.value = errorText(caught);
      }
      phase.value = "unavailable";
    }
  }
}

async function perform(action: () => Promise<void>): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try { await action(); }
  catch (caught) { error.value = errorText(caught); }
  finally { busy.value = false; }
}

function signIn(): void {
  void perform(async () => {
    await authAction("login", controller.signal, { username: username.value.normalize("NFKC").trim(), password: password.value });
    password.value = "";
    await load();
  });
}

function signOut(): void {
  void perform(async () => {
    await accountFetch("/auth/logout", { method: "POST" });
    reset();
  });
}

function retrySetup(): void {
  void perform(async () => {
    if (companion.value?.initialization_status === "failed") {
      await accountFetch("/companion/me/retry", { method: "POST" });
    }
    await load();
  });
}

onMounted(load);
onScopeDispose(() => controller.abort());
</script>

<template>
  <div class="app">
    <aside class="sidebar">
      <div class="brand">
        <p class="eyebrow">AI Companion</p>
        <h1>调试台</h1>
      </div>
      <nav class="nav" aria-label="调试台">
        <button type="button" :class="{ active: view === 'chat' }" @click="view = 'chat'">会话</button>
        <button type="button" :class="{ active: view === 'persona' }" @click="view = 'persona'">人格</button>
        <button type="button" :class="{ active: view === 'memory' }" @click="view = 'memory'">记忆</button>
        <button type="button" :class="{ active: view === 'state' }" @click="view = 'state'">状态</button>
        <button type="button" :class="{ active: view === 'decisions' }" @click="view = 'decisions'">决策</button>
        <button type="button" :class="{ active: view === 'models' }" @click="view = 'models'">模型</button>
        <button type="button" :class="{ active: view === 'status' }" @click="view = 'status'">系统</button>
      </nav>
      <div class="sidebar-foot">
        <section v-if="user" class="identity">
          <p class="identity-label">用户</p>
          <p class="identity-name">{{ user.display_name }}</p>
          <p v-if="companion">陪伴者 · {{ companion.name }}</p>
          <button type="button" class="text-button" :disabled="busy" @click="signOut">退出登录</button>
        </section>
        <p class="connection" :data-state="health?.status ?? 'unknown'">
          {{ serviceError ? "未连接" : health?.status === "ok" ? "服务正常" : "检查中" }}
        </p>
      </div>
    </aside>
    <main class="workspace">
      <StatusPanel v-if="view === 'status'" :service="service" :health="health" :error="serviceError" />
      <p v-else-if="phase === 'loading'" class="workspace-message">正在恢复账号会话</p>
      <section v-else-if="phase === 'signed-out'" class="setup">
        <header><p class="eyebrow">账号</p><h2>登录 AI Companion</h2></header>
        <form class="setup-form" @submit.prevent="signIn">
          <label>用户名<input v-model="username" name="username" autocomplete="username" required /></label>
          <label>密码<input v-model="password" name="password" type="password" autocomplete="current-password" required /></label>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="primary" type="submit" :disabled="busy">{{ busy ? "正在登录" : "登录" }}</button>
        </form>
      </section>
      <section v-else-if="phase === 'unavailable' || phase === 'setup'" class="setup">
        <p class="lead">{{ error || (companion?.initialization_status === "failed" ? "伴侣初始化失败" : "正在准备你的陪伴者") }}</p>
        <button class="primary" type="button" :disabled="busy" @click="retrySetup">重试</button>
      </section>
      <template v-else-if="user && companion">
        <DebugPanel v-if="view === 'persona' || view === 'state'" :key="user.id" account-mode
          :api-base-url="''" :user-id="user.id" :companion-id="companion.id" :section="view" />
        <ChatPanel v-else-if="view === 'chat'" :key="user.id" account-mode
          :api-base-url="''" :user-id="user.id" :companion-id="companion.id" :companion-name="companion.name" />
        <p v-else class="workspace-message">账号服务暂未开放此调试功能。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </template>
    </main>
  </div>
</template>
