import type { CapacitorConfig } from "@capacitor/cli";

const config: CapacitorConfig = {
  appId: "com.ailove.companion",
  appName: "遇见",
  webDir: "dist-android",
  server: {
    androidScheme: "https",
    cleartext: false,
  },
};

export default config;
