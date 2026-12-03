import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";

const android = new URL("../android/", import.meta.url);
const debugAssets = new URL("app/src/debug/assets/", android);
const debugConfig = new URL("capacitor.config.json", debugAssets);
const hostedOrigin = process.env.COMPANION_ANDROID_DEBUG_ORIGIN;

// Override the generated Capacitor config only for this debug build.
rmSync(debugConfig, { force: true });
if (hostedOrigin) {
  const url = URL.parse(hostedOrigin);
  if (url?.protocol !== "https:" || url.href !== `${url.origin}/`) {
    console.error("COMPANION_ANDROID_DEBUG_ORIGIN must be an HTTPS origin, for example https://companion.example.com");
    process.exit(1);
  }

  const bundledConfig = new URL("app/src/main/assets/capacitor.config.json", android);
  const config = JSON.parse(readFileSync(bundledConfig, "utf8"));
  config.server = { ...config.server, url: url.origin, appStartPath: "/mobile/" };
  mkdirSync(debugAssets, { recursive: true });
  writeFileSync(debugConfig, JSON.stringify(config, null, 2) + "\n");
}

try {
  const windows = process.platform === "win32";
  const executable = windows ? "cmd.exe" : "sh";
  const args = windows ? ["/d", "/c", "gradlew.bat", "assembleDebug"] : ["./gradlew", "assembleDebug"];
  const result = spawnSync(executable, args, {
    cwd: android,
    stdio: "inherit",
  });
  if (result.error) console.error(result.error);
  process.exitCode = result.status ?? 1;
} finally {
  rmSync(debugConfig, { force: true });
}
