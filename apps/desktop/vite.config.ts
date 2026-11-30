import { execFileSync } from "node:child_process";
import { X509Certificate } from "node:crypto";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { Agent } from "node:https";
import { defineConfig, loadEnv, type ProxyOptions } from "vite";
import vue from "@vitejs/plugin-vue";

function localHttps() {
  const directory = path.resolve(".dev-tls");
  const certFile = path.join(directory, "cert.pem");
  const keyFile = path.join(directory, "key.pem");
  const valid = existsSync(certFile) && existsSync(keyFile) &&
    Date.parse(new X509Certificate(readFileSync(certFile)).validTo) > Date.now();
  if (!valid) {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    const gitOpenSsl = path.join(process.env.ProgramFiles ?? "C:/Program Files", "Git/usr/bin/openssl.exe");
    const openssl = process.platform === "win32" && existsSync(gitOpenSsl) ? gitOpenSsl : "openssl";
    execFileSync(openssl, [
      "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365",
      "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
      "-keyout", keyFile, "-out", certFile,
    ], { stdio: "pipe", windowsHide: true });
  }
  return { cert: readFileSync(certFile), key: readFileSync(keyFile) };
}

export default defineConfig(({ command, mode, isPreview }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = new URL(env.COMPANION_ACCOUNT_URL || "http://127.0.0.1:8000");
  const user = env.COMPANION_GATEWAY_USER;
  const password = env.COMPANION_GATEWAY_PASSWORD;
  const caFile = env.COMPANION_GATEWAY_CA_FILE;
  if ((user || password) && (!user || !password || target.protocol !== "https:")) {
    throw new Error("账号网关需要 HTTPS 和完整的邀请凭据");
  }
  const proxy: ProxyOptions = { target: target.origin, changeOrigin: true };
  if (user && password) {
    proxy.headers = { Authorization: `Basic ${Buffer.from(`${user}:${password}`).toString("base64")}` };
  }
  if (caFile && target.protocol === "https:") {
    proxy.agent = new Agent({ ca: readFileSync(caFile) });
  }
  return {
    base: "./",
    plugins: [vue()],
    resolve: { dedupe: ["vue"] },
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: true,
      https: command === "serve" && !isPreview && env.VITE_COMPANION_DESKTOP_LEGACY !== "1" ? localHttps() : undefined,
      proxy: { "/api": proxy, "/health": proxy },
    },
  };
});
