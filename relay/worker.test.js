import test from "node:test";
import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

test("the personal relay accepts only signed devices and maps concurrent responses by request ID",
  { timeout: 20000 }, async t => {
    const secret = randomBytes(32).toString("base64url");
    const worker = new Miniflare(convertV4MiniflareOptions({
      host: "127.0.0.1", cf: false, modules: true, scriptPath: "worker.js", compatibilityDate: "2026-06-01",
      bindings: { RELAY_SECRET: secret },
      durableObjects: { ROOM: { className: "CompanionRoom", useSQLite: true } },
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
    const send = (ticket, body = randomBytes(40), extra = {}) => worker.dispatchFetch("https://test.local/api/companion/link", {
      method: "POST", headers: { "x-mozhou-device": ticket, ...extra }, body,
    });
    const a = device(), b = device();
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
    const [ok, revoked] = await Promise.all([send(a, bytes), send(b)]);
    assert.equal(ok.status, 200);
    assert.equal(ok.headers.get("cache-control"), "no-store");
    assert.deepEqual(Buffer.from(await ok.arrayBuffer()), bytes);
    assert.equal(revoked.status, 403);
    assert.equal((await revoked.arrayBuffer()).byteLength, 0);
    socket.close(1000);
  });
