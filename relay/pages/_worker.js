// Single mobile transport endpoint. Device tickets are checked by the paired Worker.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== "POST" || url.pathname !== "/api/companion/link" || url.search ||
        request.headers.has("origin") || request.headers.has("upgrade") || request.headers.has("authorization")) {
      return new Response(null, { status: 404, headers: { "cache-control": "no-store" } });
    }
    if (!env.RELAY) return new Response(null, { status: 503, headers: { "cache-control": "no-store" } });
    return env.RELAY.fetch(request);
  }
};
