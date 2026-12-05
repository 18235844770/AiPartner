import { fileURLToPath, URL } from "node:url";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

const root = fileURLToPath(new URL(".", import.meta.url));
const midnight = fileURLToPath(new URL("../../static/Midnight-static-assets", import.meta.url));
const slices = fileURLToPath(new URL("../../static/slices", import.meta.url));

export default defineConfig(({ mode }) => {
  const android = mode === "android";
  return {
    base: android ? "/" : "/mobile/",
    build: { outDir: android ? "dist-android" : "dist" },
    publicDir: android ? false : "public",
    plugins: [vue(), {
      name: "mobile-web-app-metadata",
      apply: "build",
      transformIndexHtml() {
        if (android) return [];
        return [
          { tag: "link", attrs: { rel: "manifest", href: "/mobile/manifest.webmanifest" } },
          { tag: "link", attrs: { rel: "apple-touch-icon", href: "/mobile/icons/apple-touch-icon.png" } },
        ];
      },
      writeBundle(options, bundle) {
        if (android || !options.dir) return;
        const revision = createHash("sha256").update(Object.keys(bundle).sort().join("\n")).digest("hex");
        const worker = join(options.dir, "sw.js");
        writeFileSync(worker, `${readFileSync(worker, "utf8")}\n// Build revision: ${revision}\n`);
      },
    }],
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
        "@slices": slices,
        "@midnight": midnight,
      },
    },
    server: {
      host: "127.0.0.1",
      port: 5174,
      strictPort: true,
      fs: {
        allow: [root, slices, midnight],
      },
      proxy: {
        "/api": {
          target: "http://127.0.0.1:8000",
          changeOrigin: true,
          configure(proxy) {
            proxy.on("proxyRes", (upstream, _request, downstream) => {
              if (!upstream.headers["content-type"]?.startsWith("text/event-stream")) return;
              upstream.once("close", () => {
                // An API restart can cut the stream without ending the response to the browser.
                if (!upstream.complete) downstream.destroy();
              });
            });
          },
        },
        "/health": {
          target: "http://127.0.0.1:8000",
          changeOrigin: true,
        },
      },
    },
  };
});
