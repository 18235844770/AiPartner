import { createPinia } from "pinia";
import { createApp } from "vue";
import { Capacitor } from "@capacitor/core";

import App from "./App.vue";
import { router } from "./router";
import { installNotificationNavigation } from "./services/notifications";
import { observePwaUpdate } from "./services/pwaUpdate";
import "./styles/global.scss";

const app = createApp(App);
app.use(createPinia());
app.use(router);
app.mount("#app");
installNotificationNavigation(router);

if (import.meta.env.PROD && !Capacitor.isNativePlatform() && "serviceWorker" in navigator) {
  void navigator.serviceWorker.register(`${import.meta.env.BASE_URL}sw.js`).then(observePwaUpdate).catch((error: unknown) => {
    console.warn("无法启用移动网页应用的离线支持", error);
  });
}
