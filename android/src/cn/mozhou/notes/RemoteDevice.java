package cn.mozhou.notes;

import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.security.keystore.KeyProperties;
import android.security.keystore.KeyProtection;
import android.util.Base64;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import javax.crypto.SecretKey;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONObject;

/** Only an opaque device identifier is returned to the WebView. */
final class RemoteDevice {
    private static final String STORE = "AndroidKeyStore";
    private static final String PREFIX = "mozhou.link.";
    static final String MARKER = "linked:";
    private static volatile String lastRoute = "";
    private static volatile long tryPrimaryAfter;

    static String route(String primary) {
        return (lastRoute.isEmpty() ? primary : lastRoute).startsWith("https:") ? "relay" : "tailscale";
    }

    private static String alias(String ticket) {
        return PREFIX + ticket.substring(0, 22);
    }

    static void forget(String old) {
        lastRoute = "";
        tryPrimaryAfter = 0;
        if (!old.startsWith(MARKER)) return;
        try {
            KeyStore store = KeyStore.getInstance(STORE);
            store.load(null);
            store.deleteEntry(alias(old.substring(MARKER.length())));
        } catch (Exception ignored) {}
    }

    private static SecretKey secret(String code) throws IOException {
        if (!code.matches("[\\w-]{43}")) throw new IOException("设备密钥无效，请重新扫码");
        return new SecretKeySpec(Base64.decode(code, Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP), "AES");
    }

    private static byte[] send(String primary, String other, String ticket, SecretKey key,
                               JSONObject message, boolean retry, int limit) throws Exception {
        byte[] bytes = message.put("ts", System.currentTimeMillis() / 1000).toString().getBytes(StandardCharsets.UTF_8);
        boolean preferOther = !other.isEmpty() && lastRoute.equals(other)
                && android.os.SystemClock.elapsedRealtime() < tryPrimaryAfter;
        String first = preferOther ? other : primary;
        String second = preferOther ? primary : other;
        int timeout = "/api/chat/ask".equals(message.optString("path")) ? 88000 : 23000;
        byte[] result;
        String used = first;
        try {
            result = LinkTransport.exchange(first, ticket, key, bytes, timeout, limit);
        } catch (IOException e) {
            if (!retry || second.isEmpty()) throw LinkTransport.failure(first, e, "", null);
            try {
                result = LinkTransport.exchange(second, ticket, key, bytes, timeout, limit);
                used = second;
            } catch (IOException backup) {
                throw LinkTransport.failure(first, e, second, backup);
            }
        }
        if (!used.equals(lastRoute)) {
            lastRoute = used;
            tryPrimaryAfter = android.os.SystemClock.elapsedRealtime() + 90000;
        }
        return result;
    }

    static synchronized void pair(SharedPreferences prefs, String body) throws IOException {
        try {
            Uri uri = Uri.parse(new JSONObject(body).getString("invite"));
            if (!"mozhou".equals(uri.getScheme()) || !"pair".equals(uri.getHost())) throw new IOException("配对码无效");
            String primary = LinkTransport.endpoint(uri.getQueryParameter("r"));
            String alt = uri.getQueryParameter("a");
            alt = alt == null ? "" : LinkTransport.endpoint(alt);
            String ticket = uri.getQueryParameter("d");
            SecretKey invitation = secret(uri.getQueryParameter("k"));
            JSONObject hello = new JSONObject().put("method", "PAIR").put("name", Build.MODEL);
            byte[] reply = send(primary, alt, ticket, invitation, hello, true, 4096);
            JSONObject credentials = new JSONObject(new String(reply, StandardCharsets.UTF_8));
            String device = credentials.getString("device");
            if (!device.matches("[\\w-]{22}\\.[\\w-]{22}")) throw new IOException("设备授权无效");
            String previous = prefs.getString("token", "");
            KeyStore store = KeyStore.getInstance(STORE);
            store.load(null);
            KeyProtection rules = new KeyProtection.Builder(KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build();
            store.setEntry(alias(device), new KeyStore.SecretKeyEntry(secret(credentials.getString("key"))), rules);
            if (!prefs.edit().putString("base_url", primary).putString("alternate", alt)
                    .putString("token", MARKER + device).commit()) {
                store.deleteEntry(alias(device));
                throw new IOException("无法保存配对，请检查设备空间");
            }
            if (previous.startsWith(MARKER)) store.deleteEntry(alias(previous.substring(MARKER.length())));
        } catch (IOException e) {
            throw readable(e);
        } catch (Exception e) {
            throw new IOException("加密配对失败，请使用最新配对码并确认证书和设备时间正确");
        }
    }

    private static IOException readable(IOException error) {
        String msg = error.getMessage();
        return msg != null && msg.matches("^(?:[\\u4e00-\\u9fff]|Tailscale ).{0,240}$") ? error
                : new IOException("远程连接失败，请检查网络、电脑在线状态和配对设置");
    }

    static byte[] request(SharedPreferences prefs, String method, String path, String body, int limit) throws IOException {
        try {
            String primary = prefs.getString("base_url", ""), other = prefs.getString("alternate", "");
            String ticket = prefs.getString("token", "").substring(MARKER.length());
            KeyStore store = KeyStore.getInstance(STORE);
            store.load(null);
            SecretKey key = (SecretKey) store.getKey(alias(ticket), null);
            if (key == null) throw new IOException("本机授权已失效，请重新配对");
            JSONObject request = new JSONObject().put("method", method).put("path", path);
            if (body != null && !body.isEmpty()) request.put("body", new JSONObject(body));
            boolean retry = "GET".equals(method) || ("/api/companion/submit".equals(path)
                    && request.getJSONObject("body").has("request_id"));
            return send(primary, other, ticket, key, request, retry, limit);
        } catch (IOException e) {
            throw readable(e);
        } catch (Exception e) {
            throw new IOException("无法读取设备授权，请重新配对");
        }
    }
}
