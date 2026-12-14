package cn.mozhou.notes;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;
import android.webkit.WebResourceResponse;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/**
 * 墨舟笔记安卓端 ↔ Windows 电脑工作台安全互联桥。
 * 严格限制：公网地址强制要求 HTTPS；HTTP 明文仅允许局域网私有网段（RFC1918）、Tailscale 组网网段（100.64/10）与本机回环。
 */
final class ServerBridge {
    private static final String PREFS = "mozhou_companion";
    private static final String KEY_URL = "base_url";
    private static final String KEY_TOKEN = "token";
    private static final int MAX_JSON_BYTES = 8 * 1024 * 1024;
    private static final int MAX_MEDIA_BYTES = 12 * 1024 * 1024;

    private ServerBridge() {}

    static boolean isPrivateOrTailscaleHost(String host) {
        if (host == null) return false;
        String h = host.trim().toLowerCase();
        if ("localhost".equals(h) || "127.0.0.1".equals(h)) return true;
        String[] parts = h.split("\\.");
        if (parts.length != 4) return false;
        int[] octets = new int[4];
        for (int i = 0; i < 4; i++) {
            try {
                octets[i] = Integer.parseInt(parts[i]);
                if (octets[i] < 0 || octets[i] > 255) return false;
            } catch (NumberFormatException e) {
                return false;
            }
        }
        int a = octets[0], b = octets[1];
        if (a == 10 || a == 127) return true;
        if (a == 192 && b == 168) return true;
        if (a == 172 && b >= 16 && b <= 31) return true;
        if (a == 100 && b >= 64 && b <= 127) return true;
        return false;
    }

    static String normalizeBaseUrl(String raw) throws IOException {
        if (raw == null || raw.trim().isEmpty()) {
            throw new IOException("请填写电脑端墨舟服务地址");
        }
        String trimmed = raw.trim().replaceAll("/+$", "");
        URL parsed = new URL(trimmed);
        String protocol = parsed.getProtocol().toLowerCase();
        if (parsed.getUserInfo() != null || parsed.getQuery() != null || parsed.getRef() != null) {
            throw new IOException("服务地址格式无效，请仅填写根地址（如 http://192.168.1.5:38484）");
        }
        if ("https".equals(protocol)) {
            return trimmed;
        }
        if ("http".equals(protocol) && isPrivateOrTailscaleHost(parsed.getHost())) {
            return trimmed;
        }
        throw new IOException("公网地址必须使用 HTTPS；仅局域网 Wi-Fi 或 Tailscale 内网 IP 支持 HTTP 直连。");
    }

    static void saveConfig(Context ctx, String rawUrl, String rawToken) throws IOException {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            RemoteDevice.forget(prefs.getString(KEY_TOKEN, ""));
            prefs.edit().remove(KEY_URL).remove(KEY_TOKEN).remove("alternate").apply();
            return;
        }
        String cleanUrl = normalizeBaseUrl(rawUrl);
        String cleanToken = rawToken == null ? "" : rawToken.trim();
        if (cleanToken.isEmpty()) {
            throw new IOException("缺少配对令牌，请从电脑端「设置 → 多端互联」复制完整配对码");
        }
        if (cleanToken.startsWith(RemoteDevice.MARKER)) throw new IOException("请使用远程配对码");
        RemoteDevice.forget(prefs.getString(KEY_TOKEN, ""));
        prefs.edit().putString(KEY_URL, cleanUrl).putString(KEY_TOKEN, cleanToken).remove("alternate").apply();
    }

    static JSONObject loadConfig(Context ctx) {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        JSONObject out = new JSONObject();
        try {
            String base = prefs.getString(KEY_URL, "");
            String token = prefs.getString(KEY_TOKEN, "");
            out.put("url", base);
            if (token.startsWith(RemoteDevice.MARKER)) {
                out.put("token", token.split("\\.")[0]);
                out.put("route", RemoteDevice.route(base));
                out.put("alternate", !prefs.getString("alternate", "").isEmpty());
            } else out.put("token", token);
        } catch (Exception ignored) {
        }
        return out;
    }

    static String requestJson(Context ctx, String method, String apiPath, String jsonBody) throws IOException {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if ("PAIR".equals(method) && "/api/companion/link".equals(apiPath)) {
            RemoteDevice.pair(prefs, jsonBody);
            return "{\"code\":0,\"data\":" + loadConfig(ctx) + "}";
        }
        String baseUrl = prefs.getString(KEY_URL, "");
        String token = prefs.getString(KEY_TOKEN, "");
        if (baseUrl == null || baseUrl.isEmpty() || token == null || token.isEmpty()) {
            throw new IOException("尚未配对电脑工作台，请先在「多端互联」中扫码或粘贴配对码。");
        }
        String cleanBase = normalizeBaseUrl(baseUrl);
        if (apiPath == null || !apiPath.startsWith("/api/") || apiPath.contains("..")) {
            throw new IOException("非法的接口路径");
        }
        if (token.startsWith(RemoteDevice.MARKER)) {
            return new String(RemoteDevice.request(prefs, method, apiPath, jsonBody, MAX_JSON_BYTES), StandardCharsets.UTF_8);
        }
        URL target = new URL(cleanBase + apiPath);
        HttpURLConnection conn = (HttpURLConnection) target.openConnection();
        try {
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(6000);
            conn.setReadTimeout(95000);
            String upperMethod = (method == null || method.trim().isEmpty()) ? "GET" : method.trim().toUpperCase();
            conn.setRequestMethod(upperMethod);
            conn.setRequestProperty("Accept", "application/json");
            conn.setRequestProperty("X-Mozhou-Token", token);

            if (jsonBody != null && !jsonBody.isEmpty() && ("POST".equals(upperMethod) || "PATCH".equals(upperMethod) || "PUT".equals(upperMethod))) {
                byte[] payload = jsonBody.getBytes(StandardCharsets.UTF_8);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(payload.length);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(payload);
                }
            }

            int status = conn.getResponseCode();
            InputStream stream = (status >= 200 && status < 400) ? conn.getInputStream() : conn.getErrorStream();
            String text = readStreamUtf8(stream, MAX_JSON_BYTES);
            if (status == 403) {
                String msg = extractErrorMsg(text, "电脑端未开启多端互联或配对令牌已失效（HTTP 403）");
                throw new IOException(msg);
            }
            if (status < 200 || status >= 300) {
                String msg = extractErrorMsg(text, "电脑服务请求失败（HTTP " + status + "）");
                throw new IOException(msg);
            }
            return text;
        } catch (java.net.ConnectException | java.net.SocketTimeoutException e) {
            throw new IOException("无法连接电脑工作台，请确认电脑已打开墨舟笔记且与手机处于同一 Wi-Fi / Tailscale 网络。");
        } finally {
            conn.disconnect();
        }
    }

    static WebResourceResponse proxyMediaResponse(Context ctx, String subPath) {
        try {
            MediaPayload payload = fetchMediaBytes(ctx, subPath, MAX_MEDIA_BYTES);
            return new WebResourceResponse(payload.mime, null, new ByteArrayInputStream(payload.bytes));
        } catch (Exception e) {
            return new WebResourceResponse(
                    "text/plain",
                    "UTF-8",
                    404,
                    "Not Found",
                    null,
                    new ByteArrayInputStream(new byte[0])
            );
        }
    }

    static String fetchMediaAsDataUrl(Context ctx, String subPath, int available) throws IOException {
        MediaPayload payload = fetchMediaBytes(ctx, subPath, Math.min(available, MAX_MEDIA_BYTES));
        return "data:" + payload.mime + ";base64," + Base64.encodeToString(payload.bytes, Base64.NO_WRAP);
    }

    private static final class MediaPayload {
        final String mime;
        final byte[] bytes;

        MediaPayload(String mime, byte[] bytes) {
            this.mime = mime;
            this.bytes = bytes;
        }
    }

    private static MediaPayload fetchMediaBytes(Context ctx, String subPath, int limit) throws IOException {
        if (limit <= 0) throw new IOException("离线配图额度已用完");
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String baseUrl = prefs.getString(KEY_URL, "");
        String token = prefs.getString(KEY_TOKEN, "");
        if (baseUrl == null || baseUrl.isEmpty() || token == null || token.isEmpty()) {
            throw new IOException("未配对电脑端");
        }
        String cleanBase = normalizeBaseUrl(baseUrl);
        if (subPath == null || subPath.contains("..") || subPath.contains("\\")) {
            throw new IOException("非法媒体路径");
        }
        String path = subPath.startsWith("/") ? subPath : ("/" + subPath);
        if (!(path.startsWith("/media/") || path.startsWith("/static/") || path.startsWith("/uploads/"))) {
            throw new IOException("仅允许加载笔记配图与静态媒体资源");
        }
        if (token.startsWith(RemoteDevice.MARKER)) {
            byte[] image = RemoteDevice.request(prefs, "GET", path, null, limit);
            if (image.length == 0 || image[0] == '{') throw new IOException("未找到配图，或图片超出远程传输上限");
            return new MediaPayload(guessImageMime(path), image);
        }
        URL target = new URL(cleanBase + path);
        HttpURLConnection conn = (HttpURLConnection) target.openConnection();
        try {
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(6000);
            conn.setReadTimeout(25000);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("X-Mozhou-Token", token);
            int status = conn.getResponseCode();
            if (status != 200) {
                throw new IOException("媒体加载失败 HTTP " + status);
            }
            String contentType = conn.getContentType();
            if (conn.getContentLengthLong() > limit) throw new IOException("图片超出空间上限");
            String mime = (contentType != null && contentType.contains("/"))
                    ? contentType.split(";")[0].trim()
                    : guessImageMime(path);
            try (InputStream in = conn.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                byte[] buf = new byte[16384];
                int total = 0;
                int n;
                while ((n = in.read(buf)) != -1) {
                    total += n;
                    if (total > limit) throw new IOException("图片超出空间上限");
                    out.write(buf, 0, n);
                }
                return new MediaPayload(mime, out.toByteArray());
            }
        } finally {
            conn.disconnect();
        }
    }

    private static String guessImageMime(String path) {
        String lower = path.toLowerCase();
        if (lower.endsWith(".png")) return "image/png";
        if (lower.endsWith(".webp")) return "image/webp";
        if (lower.endsWith(".gif")) return "image/gif";
        if (lower.endsWith(".svg")) return "image/svg+xml";
        return "image/jpeg";
    }

    private static String readStreamUtf8(InputStream stream, int maxBytes) throws IOException {
        if (stream == null) return "";
        try (InputStream in = stream; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[16384];
            int total = 0;
            int n;
            while ((n = in.read(buf)) != -1) {
                total += n;
                if (total > maxBytes) throw new IOException("返回数据超出大小上限");
                out.write(buf, 0, n);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    private static String extractErrorMsg(String rawJson, String fallback) {
        if (rawJson == null || rawJson.isEmpty()) return fallback;
        try {
            JSONObject obj = new JSONObject(rawJson);
            String msg = obj.optString("msg", "");
            if (!msg.isEmpty()) return msg;
            String detail = obj.optString("detail", "");
            if (!detail.isEmpty()) return detail;
        } catch (Exception ignored) {
        }
        return fallback;
    }
}
