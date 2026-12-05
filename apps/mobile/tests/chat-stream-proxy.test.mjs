import assert from "node:assert/strict";
import { createServer as createHttpServer } from "node:http";
import { once } from "node:events";
import test from "node:test";
import { createServer as createViteServer } from "vite";

async function listen(server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return `http://127.0.0.1:${server.address().port}`;
}

test("a dropped API event stream closes the Vite response so chat can reconnect", async (t) => {
  const upstream = createHttpServer((request, response) => {
    response.writeHead(200, { "Content-Type": "text/event-stream" });
    response.write(": keepalive\n\n");
    setTimeout(() => response.destroy(), 30);
  });
  t.after(() => { upstream.closeAllConnections(); upstream.close(); });
  const target = await listen(upstream);
  const vite = await createViteServer({
    logLevel: "silent",
    server: { middlewareMode: true, ws: false, proxy: { "/api": { target } } },
  });
  t.after(() => vite.close());
  const proxy = createHttpServer(vite.middlewares);
  t.after(() => { proxy.closeAllConnections(); proxy.close(); });
  const base = await listen(proxy);

  const signal = AbortSignal.timeout(900);
  const response = await fetch(`${base}/api/chat/stream?after_sequence=1`, { signal });
  assert.equal(response.status, 200);
  await assert.rejects(response.text(), TypeError);
  assert.equal(signal.aborted, false);
});
