import type { CapacitorConfig } from "@capacitor/cli";

const releaseOrigin = process.env.COMPANION_ANDROID_RELEASE_ORIGIN;
let hostedServer: CapacitorConfig["server"] = {};
if (releaseOrigin) {
  const url = new URL(releaseOrigin);
  if (url.protocol !== "https:" || url.href !== `${url.origin}/`) {
    throw new Error("COMPANION_ANDROID_RELEASE_ORIGIN must be an HTTPS origin");
  }
  hostedServer = { url: url.origin, appStartPath: "/mobile/" };
}

const config: CapacitorConfig = {
  appId: "com.ailove.companion",
  appName: "遇见",
  webDir: "dist-android",
  server: {
    androidScheme: "https",
    cleartext: false,
    ...hostedServer,
  },
};

export default config;
