import { DurableObject } from "cloudflare:workers";

const utf8 = new TextEncoder();
const MAX_REQUEST = 2 * 1024 * 1024;
const MAX_RESPONSE = 8 * 1024 * 1024;
const reply = (status, body = null) => new Response(body, {
  status, headers: { "cache-control": "no-store", "content-type": "application/octet-stream" },
});

function equals(a, b) {
  const left = utf8.encode(a), right = utf8.encode(b);
  return left.length === right.length && crypto.subtle.timingSafeEqual(left, right);
}

// The relay can check admission tickets but never receives the device's AES key.
async function validTicket(ticket, secret) {
  if (!/^[\w-]{22}\.[\w-]{22}$/.test(ticket)) return false;
  const [id, tag] = ticket.split(".");
  const key = await crypto.subtle.importKey("raw", utf8.encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, utf8.encode(id));
  const encoded = btoa(String.fromCharCode(...new Uint8Array(mac, 0, 16)))
    .slice(0, 22).replaceAll("+", "-").replaceAll("/", "_");
  return equals(encoded, tag);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.search || request.headers.has("origin")) return reply(403);
    if (!env.RELAY_SECRET || env.RELAY_SECRET.length < 40) return reply(503);
    if (request.method === "GET" && url.pathname === "/host") {
      if (request.headers.get("upgrade")?.toLowerCase() !== "websocket"
          || !equals(request.headers.get("authorization") || "", "Bearer " + env.RELAY_SECRET)) return reply(403);
    } else if (request.method === "POST" && url.pathname === "/api/companion/link") {
      if (!await validTicket(request.headers.get("x-mozhou-device") || "", env.RELAY_SECRET)) return reply(403);
      const length = Number(request.headers.get("content-length"));
      if (!Number.isInteger(length) || length < 28 || length > MAX_REQUEST) return reply(413);
    } else {
      return reply(404);
    }
    return env.ROOM.getByName("desktop").fetch(request);
  }
};

function hex(bytes) {
  return Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
}

export class CompanionRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.pending = new Map();
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("mz:ping", "mz:pong"));
  }

  async fetch(request) {
    if (request.method === "GET") {
      for (const old of this.ctx.getWebSockets()) old.close(1000, "reconnected");
      this.finishPending();
      const [client, host] = Object.values(new WebSocketPair());
      this.ctx.acceptWebSocket(host);
      return new Response(null, { status: 101, webSocket: client });
    }
    const body = new Uint8Array(await request.arrayBuffer());
    if (body.length < 28 || body.length > MAX_REQUEST) return reply(413);
    const host = this.ctx.getWebSockets().find(s => s.readyState === WebSocket.OPEN);
    if (!host) return reply(503);
    if (this.pending.size >= 12) return reply(429);
    const frame = new Uint8Array(38 + body.length);
    crypto.getRandomValues(frame.subarray(0, 16));
    frame.set(utf8.encode(request.headers.get("x-mozhou-device").slice(0, 22)), 16);
    frame.set(body, 38);
    const id = hex(frame.subarray(0, 16));
    return new Promise(resolve => {
      const done = response => {
        clearTimeout(timer);
        this.pending.delete(id);
        resolve(response);
      };
      const timer = setTimeout(() => done(reply(504)), 85000);
      this.pending.set(id, done);
      try { host.send(frame); } catch { done(reply(503)); }
    });
  }

  webSocketMessage(ws, message) {
    if (ws.readyState !== WebSocket.OPEN || typeof message === "string") return;
    const frame = new Uint8Array(message);
    if (frame.length < 18) return;
    const done = this.pending.get(hex(frame.subarray(0, 16)));
    if (!done) return;
    const status = new DataView(message).getUint16(16);
    if (frame.length > MAX_RESPONSE + 18) return done(reply(413));
    done(status === 200 ? reply(200, frame.slice(18)) : reply([403, 413, 429].includes(status) ? status : 503));
  }

  finishPending() {
    for (const done of this.pending.values()) done(reply(503));
  }

  webSocketClose(ws) {
    if (!this.ctx.getWebSockets().some(s => s !== ws && s.readyState === WebSocket.OPEN)) this.finishPending();
  }

  webSocketError(ws) {
    this.webSocketClose(ws);
  }
}
