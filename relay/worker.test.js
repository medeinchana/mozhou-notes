import test from "node:test";
import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

test("the personal relay accepts only signed devices and maps concurrent responses by request ID",
  { timeout: 20000 }, async t => {
    const secret = randomBytes(32).toString("base64url");
    const worker = new Miniflare(convertV4MiniflareOptions({
      host: "127.0.0.1", cf: false,
      workers: [
        {
          name: "mobile", modules: true, scriptPath: "pages/_worker.js", compatibilityDate: "2026-06-01",
          routes: ["example.pages.dev/*"], serviceBindings: { RELAY: "mozhou-relay" },
        },
        {
          name: "mozhou-relay", modules: true, scriptPath: "worker.js", compatibilityDate: "2026-06-01",
          routes: ["test.local/*"], bindings: { RELAY_SECRET: secret },
          durableObjects: { ROOM: { className: "CompanionRoom", useSQLite: true } },
        },
      ],
    }));
    t.after(() => worker.dispose());
    const device = () => {
      const id = randomBytes(16).toString("base64url");
      const mac = createHmac("sha256", secret).update(id).digest();
      return id + "." + mac.subarray(0, 16).toString("base64url");
    };
    const host = token => worker.dispatchFetch("https://test.local/host", {
      headers: { upgrade: "websocket", authorization: "Bearer " + token },
    });
    const link = origin => (ticket, body = randomBytes(40), extra = {}) => worker.dispatchFetch(origin + "/api/companion/link", {
      method: "POST", headers: { "x-mozhou-device": ticket, ...extra }, body,
    });
    const send = link("https://test.local"), viaPages = link("https://example.pages.dev");

    const a = device(), b = device();
    assert.equal((await worker.dispatchFetch("https://example.pages.dev/host", {
      headers: { upgrade: "websocket", authorization: "Bearer " + secret },
    })).status, 404);
    for (const path of ["/", "/api/companion/remote", "/api/companion/link?debug=1"]) {
      assert.equal((await worker.dispatchFetch("https://example.pages.dev" + path, { method: "POST" })).status, 404);
    }
    assert.equal((await viaPages(a, randomBytes(40), { origin: "https://example.org" })).status, 404);
    assert.equal((await viaPages(a, randomBytes(40), { authorization: "Bearer " + secret })).status, 404);
    assert.equal((await worker.dispatchFetch("https://example.pages.dev/api/companion/link")).status, 404);
    assert.equal((await viaPages("invalid")).status, 403);
    assert.equal((await viaPages(a)).status, 503);
    assert.equal((await host("invalid")).status, 403);
    assert.equal((await send(a.slice(0, 22) + b.slice(22))).status, 403);
    assert.equal((await send(a, randomBytes(4))).status, 413);
    assert.equal((await send(a, randomBytes(40), { origin: "https://example.org" })).status, 403);
    assert.equal((await send(a)).status, 503);
    const socket = (await host(secret)).webSocket;
    const frames = [];
    socket.addEventListener("message", event => {
      frames.push(Buffer.from(event.data));
      if (frames.length !== 2) return;
      for (const frame of frames.reverse()) {
        const id = frame.subarray(16, 38).toString();
        const status = id === a.slice(0, 22) ? 200 : 403;
        socket.send(Buffer.concat([frame.subarray(0, 16), Buffer.from([status >> 8, status & 255]), frame.subarray(38)]));
      }
    });
    socket.accept();
    const bytes = randomBytes(1024);
    const [ok, revoked] = await Promise.all([viaPages(a, bytes), send(b)]);
    assert.equal(ok.status, 200);
    assert.equal(ok.headers.get("cache-control"), "no-store");
    assert.deepEqual(Buffer.from(await ok.arrayBuffer()), bytes);
    assert.equal(revoked.status, 403);
    assert.equal((await revoked.arrayBuffer()).byteLength, 0);
    socket.close(1000);
  });
