package cn.mozhou.notes;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.Arrays;
import javax.crypto.Cipher;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.SSLException;

/** One encrypted exchange shared by Tailscale and the HTTPS relay. */
final class LinkTransport {
    private static final int LIMIT = 8 * 1024 * 1024;

    static String endpoint(String raw) throws IOException {
        if (raw == null || raw.isEmpty()) throw new IOException("配对地址不完整，请重新扫码");
        URL url = new URL(raw);
        String host = url.getHost();
        if (url.getUserInfo() != null || url.getQuery() != null || url.getRef() != null
                || !(url.getPath().isEmpty() || "/".equals(url.getPath())) || !host.matches("[a-z0-9.-]{1,120}"))
            throw new IOException("远程地址无效，请重新扫码");
        if (raw.endsWith("/")) raw = raw.substring(0, raw.length() - 1);
        if ("https".equals(url.getProtocol()) && url.getPort() == -1) return raw;
        if ("http".equals(url.getProtocol()) && url.getPort() > 0 && url.getPort() <= 65535
                && host.matches("100\\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\\.[0-9]{1,3}\\.[0-9]{1,3}")) {
            for (String part : host.split("\\.")) if (Integer.parseInt(part) > 255) throw new IOException("组网地址无效");
            return raw;
        }
        throw new IOException("远程连接仅支持 Tailscale 地址或 HTTPS 中继");
    }

    private static String describe(String base, IOException error) {
        boolean relay = base.startsWith("https:");
        String route = relay ? "中继" : "Tailscale 直连";
        if (error instanceof UnknownHostException) return route + "域名解析失败，请换个网络重试。";
        if (error instanceof SSLException) return route + "证书或安全连接异常，请检查设备时间和网络。";
        if (error instanceof SocketTimeoutException) return route + "连接超时。";
        if (error instanceof ConnectException || error instanceof NoRouteToHostException)
            return relay ? "无法连接中继，请切换 Wi-Fi 或流量重试。" : "Tailscale 直连不可达，请检查两端是否已组网。";
        String message = error.getMessage();
        if (message != null && message.matches("^[\\u4e00-\\u9fff].{0,100}$"))
            return route + " · " + message + (message.endsWith("。") ? "" : "。");
        return route + "网络连接中断。";
    }

    static IOException failure(String first, IOException original, String second, IOException backup) {
        String reason = describe(first, original);
        if (backup != null) reason += " " + describe(second, backup);
        return new IOException(reason);
    }

    static byte[] exchange(String base, String ticket, SecretKey key, byte[] request, int timeout, int limit)
            throws IOException {
        if (!ticket.matches("[\\w-]{22}\\.[\\w-]{22}")) throw new IOException("请重新配对电脑");
        if (request.length > 2 * 1024 * 1024 - 28) throw new IOException("内容过大，请改用局域网");
        HttpURLConnection conn = (HttpURLConnection) new URL(endpoint(base) + "/api/companion/link").openConnection();
        String uid = ticket.substring(0, 22);
        try {
            Cipher out = Cipher.getInstance("AES/GCM/NoPadding");
            out.init(Cipher.ENCRYPT_MODE, key);
            out.updateAAD(("MZ1/q/" + uid).getBytes(StandardCharsets.US_ASCII));
            byte[] nonce = out.getIV();
            byte[] encrypted = out.doFinal(request);
            if (nonce.length != 12) throw new IOException("设备加密组件不兼容");
            conn.setRequestMethod("POST");
            conn.setUseCaches(false);
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(base.startsWith("https:") ? 9000 : 4500);
            conn.setReadTimeout(timeout);
            conn.setRequestProperty("Content-Type", "application/octet-stream");
            conn.setRequestProperty("X-Mozhou-Device", ticket);
            conn.setDoOutput(true);
            conn.setFixedLengthStreamingMode(nonce.length + encrypted.length);
            try (OutputStream stream = conn.getOutputStream()) {
                stream.write(nonce);
                stream.write(encrypted);
            }
            int status = conn.getResponseCode();
            if (status == 403) throw new IOException("配对已失效或通道已关闭。请检查两端时间，必要时重新扫码。");
            if (status == 413) throw new IOException("内容超出远程传输上限，请改用局域网");
            if (status == 429) throw new IOException("电脑请求较多，请稍后重试");
            if (status == 503) throw new IOException("电脑端未就绪，请检查工作台连接状态");
            if (status == 504) throw new IOException("电脑响应超时，请稍后再试");
            if (status != 200) throw new IOException("服务返回 HTTP " + status + "，请检查配对地址");
            int max = Math.min(LIMIT, limit + 28);
            if (conn.getContentLengthLong() > max) throw new IOException("内容超出本次传输上限");
            try (InputStream in = conn.getInputStream(); ByteArrayOutputStream bytes = new ByteArrayOutputStream()) {
                byte[] buf = new byte[16384];
                int n;
                while ((n = in.read(buf)) != -1) {
                    if (bytes.size() + n > max) throw new IOException("内容超出本次传输上限");
                    bytes.write(buf, 0, n);
                }
                byte[] data = bytes.toByteArray();
                if (data.length < 28) throw new IOException("未收到完整的加密回复");
                Cipher dec = Cipher.getInstance("AES/GCM/NoPadding");
                dec.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, Arrays.copyOf(data, 12)));
                dec.updateAAD(("MZ1/s/" + uid).getBytes(StandardCharsets.US_ASCII));
                dec.updateAAD(nonce);
                return dec.doFinal(data, 12, data.length - 12);
            }
        } catch (GeneralSecurityException error) {
            throw new IOException("无法验证电脑回复，请重新配对");
        } finally {
            conn.disconnect();
        }
    }
}
