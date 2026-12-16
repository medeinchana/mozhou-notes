package cn.mozhou.notes;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.SSLException;

/**
 * 手机端直连 OpenAI 兼容流式问答传输层（纯 JDK 实现，便于本机回环单测与主线程零阻塞流式推送）。
 * 公网地址强制要求 HTTPS，仅局域网/Tailscale/本机回环允许 HTTP（如局域网 Ollama）。
 */
final class AiClient {
    interface ChunkReceiver {
        void onRawBatch(String rawLines);
    }

    static final class ActiveStream {
        final AtomicBoolean cancelled = new AtomicBoolean(false);
        volatile HttpURLConnection connection;

        void cancel() {
            cancelled.set(true);
            HttpURLConnection conn = connection;
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Exception ignored) {
                }
            }
        }
    }

    private AiClient() {}

    static String maskKey(String rawKey) {
        if (rawKey == null) return "";
        String k = rawKey.trim();
        if (k.isEmpty()) return "";
        if (k.length() <= 8) return "••••" + k.substring(Math.max(0, k.length() - 2));
        return k.substring(0, 3) + "••••" + k.substring(k.length() - 4);
    }

    static boolean isPrivateHost(String host) {
        if (host == null) return false;
        String h = host.trim().toLowerCase();
        if ("localhost".equals(h) || "127.0.0.1".equals(h)) return true;
        String[] parts = h.split("\\.");
        if (parts.length != 4) return false;
        int[] o = new int[4];
        for (int i = 0; i < 4; i++) {
            try {
                o[i] = Integer.parseInt(parts[i]);
                if (o[i] < 0 || o[i] > 255) return false;
            } catch (NumberFormatException e) {
                return false;
            }
        }
        if (o[0] == 10 || o[0] == 127) return true;
        if (o[0] == 192 && o[1] == 168) return true;
        if (o[0] == 172 && o[1] >= 16 && o[1] <= 31) return true;
        if (o[0] == 100 && o[1] >= 64 && o[1] <= 127) return true;
        return false;
    }

    static String chatEndpoint(String rawBaseUrl) throws IOException {
        if (rawBaseUrl == null || rawBaseUrl.trim().isEmpty()) {
            throw new IOException("请先填写 AI 接口地址（Base URL）");
        }
        String trimmed = rawBaseUrl.trim().replaceAll("/+$", "");
        URL parsed;
        try {
            parsed = new URL(trimmed);
        } catch (Exception e) {
            throw new IOException("AI 接口地址格式无效，请以 https:// 开头");
        }
        String protocol = parsed.getProtocol().toLowerCase();
        if (parsed.getUserInfo() != null || parsed.getQuery() != null || parsed.getRef() != null) {
            throw new IOException("接口地址请勿包含账号参数或查询串");
        }
        if (!"https".equals(protocol) && !("http".equals(protocol) && isPrivateHost(parsed.getHost()))) {
            throw new IOException("公网 AI 接口必须使用 HTTPS 加密地址");
        }
        String path = parsed.getPath() == null ? "" : parsed.getPath().replaceAll("/+$", "");
        String origin = protocol + "://" + parsed.getAuthority();
        if (path.toLowerCase().endsWith("/chat/completions")) {
            return origin + path;
        }
        if (path.isEmpty()) {
            return origin + "/v1/chat/completions";
        }
        return origin + path + "/chat/completions";
    }

    static void streamChat(
            String baseUrl,
            String apiKey,
            byte[] jsonBody,
            ActiveStream handle,
            ChunkReceiver receiver
    ) throws IOException {
        String targetUrl = chatEndpoint(baseUrl);
        HttpURLConnection conn = (HttpURLConnection) new URL(targetUrl).openConnection();
        handle.connection = conn;
        try {
            conn.setInstanceFollowRedirects(false);
            conn.setUseCaches(false);
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(90000);
            conn.setRequestMethod("POST");
            conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
            conn.setRequestProperty("Accept", "text/event-stream, application/json");
            if (apiKey != null && !apiKey.trim().isEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer " + apiKey.trim());
            }
            conn.setDoOutput(true);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(jsonBody);
            }

            int status = conn.getResponseCode();
            if (status < 200 || status >= 300) {
                String errSnippet = readErrorSnippet(conn.getErrorStream());
                if (status == 401 || status == 403) {
                    throw new IOException("API Key 无效或无权限（HTTP " + status + "）" + errSnippet);
                }
                if (status == 402) {
                    throw new IOException("AI 账号余额不足（HTTP 402）" + errSnippet);
                }
                if (status == 404) {
                    throw new IOException("接口地址或模型名称不存在（HTTP 404）" + errSnippet);
                }
                if (status == 429) {
                    throw new IOException("AI 接口请求过于频繁或额度受限（HTTP 429）" + errSnippet);
                }
                throw new IOException("AI 服务请求失败（HTTP " + status + "）" + errSnippet);
            }

            try (InputStream in = conn.getInputStream();
                 BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
                StringBuilder batch = new StringBuilder();
                long lastFlush = System.currentTimeMillis();
                String line;
                while (!handle.cancelled.get() && (line = reader.readLine()) != null) {
                    if (line.isEmpty() || line.startsWith(":")) continue;
                    if (batch.length() > 0) batch.append('\n');
                    batch.append(line);
                    if ("data: [DONE]".equals(line.trim())) {
                        break;
                    }
                    long now = System.currentTimeMillis();
                    if (now - lastFlush >= 32 || batch.length() >= 2048) {
                        receiver.onRawBatch(batch.toString());
                        batch.setLength(0);
                        lastFlush = now;
                    }
                }
                if (!handle.cancelled.get() && batch.length() > 0) {
                    receiver.onRawBatch(batch.toString());
                }
            }
        } catch (IOException e) {
            if (handle.cancelled.get()) return;
            if (e instanceof UnknownHostException) {
                throw new IOException("无法解析 AI 接口域名，请检查手机网络连接");
            }
            if (e instanceof SSLException) {
                throw new IOException("AI 接口 HTTPS 安全连接异常，请检查网络与系统时间");
            }
            if (e instanceof SocketTimeoutException) {
                throw new IOException("连接 AI 接口超时，请稍后重试");
            }
            if (e instanceof ConnectException) {
                throw new IOException("无法连接 AI 接口服务器，请检查网络或地址");
            }
            throw e;
        } finally {
            handle.connection = null;
            conn.disconnect();
        }
    }

    private static String readErrorSnippet(InputStream err) {
        if (err == null) return "";
        try (InputStream in = err; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1 && out.size() < 8192) {
                out.write(buf, 0, n);
            }
            String raw = new String(out.toByteArray(), StandardCharsets.UTF_8).trim();
            int idx = raw.indexOf("\"message\"");
            if (idx >= 0) {
                int colon = raw.indexOf(':', idx);
                int q1 = colon >= 0 ? raw.indexOf('"', colon + 1) : -1;
                int q2 = q1 >= 0 ? raw.indexOf('"', q1 + 1) : -1;
                if (q1 >= 0 && q2 > q1) {
                    String extracted = raw.substring(q1 + 1, Math.min(q2, q1 + 140)).trim();
                    if (!extracted.isEmpty()) return "：" + extracted;
                }
            }
            return "";
        } catch (Exception ignored) {
            return "";
        }
    }
}
