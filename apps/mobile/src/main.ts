import { createPinia } from "pinia";
import { createApp } from "vue";

import App from "./App.vue";
import { router } from "./router";
import "./styles/global.scss";

const app = createApp(App);
app.use(createPinia());
app.use(router);
app.mount("#app");

if (import.meta.env.PROD && import.meta.env.MODE !== "android" && "serviceWorker" in navigator) {
  void navigator.serviceWorker.register(`${import.meta.env.BASE_URL}sw.js`).catch((error: unknown) => {
    console.warn("无法启用移动网页应用的离线支持", error);
  });
}
