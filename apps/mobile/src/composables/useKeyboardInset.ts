import { onMounted, onUnmounted } from "vue";

export function useKeyboardInset(): void {
  const viewport = window.visualViewport;
  const style = document.documentElement.style;

  function update(): void {
    if (viewport && viewport.height > 0) {
      style.setProperty("--app-viewport-height", `${viewport.height}px`);
      style.setProperty("--app-viewport-top", `${viewport.offsetTop}px`);
    } else {
      style.removeProperty("--app-viewport-height");
      style.removeProperty("--app-viewport-top");
    }
    const inset = viewport ? Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop) : 0;
    style.setProperty("--keyboard-inset", `${inset}px`);
  }

  onMounted(() => {
    update();
    window.addEventListener("resize", update);
    viewport?.addEventListener("resize", update);
    viewport?.addEventListener("scroll", update);
  });

  onUnmounted(() => {
    window.removeEventListener("resize", update);
    viewport?.removeEventListener("resize", update);
    viewport?.removeEventListener("scroll", update);
    style.removeProperty("--app-viewport-height");
    style.removeProperty("--app-viewport-top");
    style.removeProperty("--keyboard-inset");
  });
}
