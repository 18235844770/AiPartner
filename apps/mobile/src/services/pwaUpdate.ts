import { ref } from "vue";

export const pwaUpdateAvailable = ref(false);
let registration: ServiceWorkerRegistration | undefined;
let activating = false;

export function observePwaUpdate(value: ServiceWorkerRegistration): void {
  registration = value;
  const showWaiting = () => { if (value.waiting && navigator.serviceWorker.controller) pwaUpdateAvailable.value = true; };
  showWaiting();
  value.addEventListener("updatefound", () => {
    value.installing?.addEventListener("statechange", showWaiting);
  });
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (activating) { activating = false; window.location.reload(); }
  });
}

export function activatePwaUpdate(): void {
  if (!registration?.waiting || activating) return;
  activating = true;
  registration.waiting.postMessage({ type: "ACTIVATE_UPDATE" });
}
