import { Capacitor, registerPlugin } from "@capacitor/core";
import { reactive } from "vue";
import { accountFetch } from "./account";

interface Version { versionCode: number; versionName: string }
export interface Release { version_code: number; version_name: string; minimum_version_code: number; release_notes: string; apk_size: number; sha256: string; published_at: string }
interface Check { status: "none" | "optional" | "required"; latest: Release | null; download_url: string | null }
interface NativeUpdate {
  getVersion(): Promise<Version>;
  begin(input: { size: number; versionCode: number; sha256: string }): Promise<void>;
  append(input: { data: string }): Promise<void>;
  finish(): Promise<void>;
  cancel(): Promise<void>;
  install(): Promise<{ permissionRequired: boolean }>;
}
const native = registerPlugin<NativeUpdate>("AppUpdate");
export const isAndroidUpdate = Capacitor.getPlatform() === "android" && Capacitor.isPluginAvailable("AppUpdate");
export const updateState = reactive({ result: null as Check | null, visible: false, busy: false, progress: 0, ready: false, message: "", version: "", history: [] as Release[] });

export async function checkUpdate(manual = false): Promise<void> {
  if (!isAndroidUpdate || updateState.busy) return;
  updateState.busy = true;
  if (manual) updateState.visible = true;
  updateState.message = "";
  try {
    const version = await native.getVersion();
    updateState.version = version.versionName;
    const response = await fetch(`/api/updates/android/check?version_code=${version.versionCode}`, { cache: "no-store", credentials: "same-origin" });
    if (!response.ok) throw new Error("版本检查失败");
    const result: Check = await response.json();
    updateState.result = result;
    updateState.ready = false;
    updateState.progress = 0;
    if (result.status !== "none") updateState.visible = true;
    else updateState.message = "当前已是最新版本";
  } catch { updateState.message = "无法检查更新，请检查网络后重试。"; }
  finally { updateState.busy = false; }
}

export async function downloadUpdate(): Promise<void> {
  const release = updateState.result?.latest;
  const path = updateState.result?.download_url;
  if (!release || path !== `/api/updates/android/${release.version_code}/apk` || updateState.busy) return;
  updateState.busy = true;
  updateState.progress = 0;
  updateState.ready = false;
  updateState.message = "";
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  try {
    // Use the same authenticated WebView origin; never export gateway credentials to the native bridge.
    const response = await fetch(path, { cache: "no-store", credentials: "same-origin", redirect: "error" });
    if (!response.ok || !response.body) throw new Error("下载失败");
    await native.begin({ size: release.apk_size, versionCode: release.version_code, sha256: release.sha256 });
    reader = response.body.getReader();
    let received = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      for (let i = 0; i < value.length; i += 32768) {
        const part = value.subarray(i, i + 32768);
        await native.append({ data: btoa(String.fromCharCode(...part)) });
        received += part.length;
        updateState.progress = Math.min(100, Math.floor(received * 100 / release.apk_size));
      }
    }
    await native.finish();
    updateState.ready = true;
    updateState.message = "校验完成，可以安装。";
  } catch { await native.cancel().catch(() => {}); updateState.message = "下载或校验失败，请重试。"; }
  finally { await reader?.cancel().catch(() => {}); updateState.busy = false; }
}

export async function installUpdate(): Promise<void> {
  if (!updateState.ready) return;
  try {
    const result = await native.install();
    updateState.message = result.permissionRequired ? "请允许此应用安装未知来源应用，然后返回点击安装。" : "请在系统安装器中确认；取消后可以再次安装。";
  } catch { updateState.message = "无法打开系统安装器，请重试。"; }
}

export async function loadHistory(): Promise<void> {
  try {
    const response = await fetch("/api/updates/android/history", { cache: "no-store", credentials: "same-origin" });
    if (response.ok) updateState.history = await response.json();
  } catch { updateState.message = "历史版本暂不可用"; }
}

export async function reportInstalledVersion(): Promise<void> {
  if (!isAndroidUpdate) return;
  const version = await native.getVersion();
  const key = "companion.push.device";
  const deviceId = localStorage.getItem(key) ?? crypto.randomUUID();
  await accountFetch("/devices/register", { method: "POST", body: JSON.stringify({
    device_id: deviceId, platform: "android", app_version: version.versionName,
  }) });
  localStorage.setItem(key, deviceId);
}
