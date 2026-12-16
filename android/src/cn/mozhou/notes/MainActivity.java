package cn.mozhou.notes;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Color;
import android.provider.OpenableColumns;
import android.net.Uri;
import android.os.Bundle;
import android.os.Looper;
import android.util.Base64;
import android.view.WindowManager;
import android.webkit.*;
import android.widget.Toast;
import java.io.*;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final String ORIGIN = "https://appassets.androidplatform.net";
    private static final int MEDIA = 1, TEXT = 2, EXPORT = 3, SCAN = 4;
    private PermissionRequest cameraRequest;
    private Uri sharedMedia;
    private String mediaId, mediaName;
    private long mediaLength;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final ExecutorService networkPool = Executors.newFixedThreadPool(4);
    private final java.util.concurrent.ConcurrentHashMap<String, AiClient.ActiveStream> aiStreams =
            new java.util.concurrent.ConcurrentHashMap<>();
    private WebView browser;
    private ValueCallback<Uri[]> documents;
    private String exportData;
    private boolean busy;
    private volatile String pendingIntentPayload;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        worker.execute(() -> SpeechFiles.temporaryBytes(getCacheDir(), true, System.currentTimeMillis() - 86400000L));
        captureIncomingIntent(getIntent(), false);

        browser = new WebView(this);
        browser.setBackgroundColor(Color.rgb(249, 247, 240));
        WebSettings settings = browser.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        browser.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                if (target != null) {
                    String scheme = target.getScheme();
                    if ("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme) || "obsidian".equalsIgnoreCase(scheme)) {
                        if (!target.toString().startsWith(ORIGIN + "/")) {
                            try {
                                startActivity(new Intent(Intent.ACTION_VIEW, target));
                            } catch (Exception ignored) {
                            }
                        }
                    }
                }
                return true;
            }

            @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                String path = url.getPath();
                if (url.toString().startsWith(ORIGIN + "/") && path != null) {
                    if (path.startsWith("/remote-media/")) {
                        String subPath = path.substring("/remote-media".length());
                        return ServerBridge.proxyMediaResponse(MainActivity.this, subPath);
                    }
                    if (path.matches("/(index\\.html|(?:assets|brand)/[\\w.-]+\\.(?:js|css|webp|svg|png|jpe?g|woff2?|ttf))")) {
                        String mime = path.endsWith(".js") ? "text/javascript" :
                                path.endsWith(".css") ? "text/css" : path.endsWith(".html") ? "text/html" :
                                path.endsWith(".svg") ? "image/svg+xml" : path.endsWith(".webp") ? "image/webp" :
                                path.endsWith(".png") ? "image/png" :
                                (path.endsWith(".jpg") || path.endsWith(".jpeg")) ? "image/jpeg" :
                                "font/" + path.substring(path.lastIndexOf('.') + 1);
                        try {
                            return new WebResourceResponse(mime, null, getAssets().open("web" + path));
                        } catch (IOException ignored) {
                        }
                    }
                }
                return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", null, new ByteArrayInputStream(new byte[0]));
            }
        });

        browser.setWebChromeClient(new WebChromeClient() {
            @Override public void onPermissionRequest(PermissionRequest request) {
                String origin = request.getOrigin().toString();
                String[] resources = request.getResources();
                if ((!origin.equals(ORIGIN) && !origin.equals(ORIGIN + "/")) || cameraRequest != null
                        || resources.length != 1 || !PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resources[0])) {
                    request.deny();
                } else if (checkSelfPermission(android.Manifest.permission.CAMERA) == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    request.grant(resources);
                } else {
                    cameraRequest = request;
                    requestPermissions(new String[]{android.Manifest.permission.CAMERA}, SCAN);
                }
            }

            @Override public void onPermissionRequestCanceled(PermissionRequest request) {
                if (request == cameraRequest) cameraRequest = null;
            }

            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (documents != null) documents.onReceiveValue(null);
                documents = callback;
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                picker.setType("*/*");
                startActivityForResult(picker, TEXT);
                return true;
            }
        });

        browser.addJavascriptInterface(new Bridge(), "Mozhou");
        setContentView(browser);
        browser.loadUrl(ORIGIN + "/index.html");
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code != SCAN || cameraRequest == null) return;
        PermissionRequest request = cameraRequest;
        cameraRequest = null;
        if (results.length == 1 && results[0] == android.content.pm.PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
        } else request.deny();
    }

    @Override protected void onResume() {
        super.onResume();
        emit("resume", "null");
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        captureIncomingIntent(intent, true);
    }

    private void captureIncomingIntent(Intent intent, boolean notifyImmediately) {
        if (intent == null) return;
        String action = intent.getAction();
        try {
            if (Intent.ACTION_SEND.equals(action)) {
                String type = intent.getType();
                if (type != null && (type.startsWith("video/") || type.startsWith("audio/"))) {
                    Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
                    if (uri == null || !"content".equals(uri.getScheme())) return;
                    receiveMedia(uri);

                    return;
                }
                CharSequence shared = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
                if (shared != null && shared.toString().trim().length() > 0) {
                    JSONObject payload = new JSONObject()
                            .put("kind", "share")
                            .put("text", shared.toString().trim());
                    pendingIntentPayload = payload.toString();
                    if (notifyImmediately) {
                        emit("intent", pendingIntentPayload);
                    }
                }
            } else if (Intent.ACTION_VIEW.equals(action)) {
                Uri data = intent.getData();
                if (data != null && "mozhou".equalsIgnoreCase(data.getScheme())) {
                    JSONObject payload = new JSONObject()
                            .put("kind", "pair")
                            .put("uri", data.toString());
                    pendingIntentPayload = payload.toString();
                    if (notifyImmediately) {
                        emit("intent", pendingIntentPayload);
                    }
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void receiveMedia(Uri uri) {
        String id = java.util.UUID.randomUUID().toString();
        mediaId = id;
        sharedMedia = null;
        worker.execute(() -> {
            String name = "";
            long size = -1;
            String[] columns = {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
            try (Cursor cursor = getContentResolver().query(uri, columns, null, null, null)) {
                if (cursor != null && cursor.moveToFirst()) {
                    int label = cursor.getColumnIndex(columns[0]), bytes = cursor.getColumnIndex(columns[1]);
                    if (label >= 0 && !cursor.isNull(label)) name = cursor.getString(label);
                    if (bytes >= 0 && !cursor.isNull(bytes)) size = cursor.getLong(bytes);
                }
            } catch (Exception ignored) {}
            if (!name.contains(".")) {
                try {
                    String mime = getContentResolver().getType(uri);
                    String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime);
                    if (ext != null) name = (name.isEmpty() ? "音视频" : name) + "." + ext;
                } catch (Exception ignored) {}
            }
            final String display = name;
            final long length = size;
            runOnUiThread(() -> {
                if (!id.equals(mediaId) || isDestroyed()) return;
                try {
                    if (display.isEmpty()) throw new IOException();
                    sharedMedia = uri;
                    mediaName = display;
                    mediaLength = length;
                    JSONObject file = new JSONObject().put("id", id).put("name", display).put("bytes", length);
                    pendingIntentPayload = new JSONObject().put("kind", "media").put("file", file).toString();
                    emit("intent", pendingIntentPayload);
                } catch (Exception e) { message("无法读取文件名，请在文件管理器中重新选择"); }
            });
        });
    }

    private final class Bridge {
        @JavascriptInterface public void inspectStorage() {
            networkPool.execute(() -> {
                JSONObject out = new JSONObject();
                try {
                    File root = getNoBackupFilesDir();
                    out.put("apk", new File(getPackageCodePath()).length())
                            .put("free", root.getUsableSpace())
                            .put("model", SpeechFiles.modelBytes(root, false))
                            .put("temporary", SpeechFiles.temporaryBytes(getCacheDir(), false, Long.MAX_VALUE));
                    android.app.usage.StorageStatsManager manager = getSystemService(android.app.usage.StorageStatsManager.class);
                    android.app.usage.StorageStats stats = manager.queryStatsForUid(getApplicationInfo().storageUuid, android.os.Process.myUid());
                    out.put("used", stats.getAppBytes() + stats.getDataBytes());
                } catch (Exception ignored) {}
                emit("disk", out.toString());
            });
        }


        @JavascriptInterface public void storageAction(String action) {
            runOnUiThread(() -> {
                if (busy) { emit("error", JSONObject.quote("请等待当前操作结束")); return; }
                busy = true;
                worker.execute(() -> {
                    try {
                        if ("model".equals(action)) {
                            SpeechFiles.modelBytes(getNoBackupFilesDir(), true);
                        } else if ("temporary".equals(action)) {
                            if (SpeechFiles.temporaryBytes(getCacheDir(), true, Long.MAX_VALUE) != 0)
                                throw new IOException("部分文件正在使用，请稍后重试");
                        } else throw new IOException("暂不支持此操作");
                        emit("storage", JSONObject.quote(action));
                    } catch (Exception e) {
                        emit("error", JSONObject.quote(e instanceof IOException && e.getMessage() != null
                                ? e.getMessage() : "存储操作失败，请稍后重试"));
                    } finally {
                        runOnUiThread(() -> busy = false);
                    }
                });
            });
        }

        @JavascriptInterface public void pickMedia() {
            runOnUiThread(() -> {
                if (busy) return;
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                picker.setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"video/*", "audio/*"});
                startActivityForResult(picker, MEDIA);
            });
        }

        @JavascriptInterface public void uploadMedia(String id) {
            runOnUiThread(() -> {
                if (sharedMedia == null || !mediaId.equals(id) || busy) {
                    emit("error", JSONObject.quote("文件已变化或正在处理，请重新确认"));
                    return;
                }
                final Uri uri = sharedMedia;
                final String name = mediaName;
                final long length = mediaLength;
                JSONObject config = ServerBridge.loadConfig(MainActivity.this);
                busy = true;
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                worker.execute(() -> {
                    try (InputStream in = getContentResolver().openInputStream(uri)) {
                        String base = ServerBridge.normalizeBaseUrl(config.optString("url"));
                        String token = config.optString("token");
                        if (token.startsWith(RemoteDevice.MARKER)) throw new IOException("远程连接可投递链接，发送本机文件请切换至局域网");
                        if (token.isEmpty()) throw new IOException("请先连接电脑");
                        String raw = MultipartUpload.send(base, token, name, length, in,
                                percent -> emit("progress", "[\"正在发送到电脑\"," + percent + "]"));
                        JSONObject reply = new JSONObject(raw);
                        if (reply.optInt("code", -1) != 0) throw new IOException(reply.optString("msg", "电脑未接收文件"));
                        String url = reply.getJSONObject("data").getString("url");
                        emit("uploaded", new JSONObject().put("id", id).put("url", url).toString());
                    } catch (Exception e) {
                        String reason = e.getMessage();
                        if (!(e instanceof IOException) || reason == null || !reason.matches("^[\\u4e00-\\u9fff].{0,120}$"))
                            reason = "文件发送失败，请确认电脑在线、网络稳定并重新选择文件";
                        emit("error", JSONObject.quote(reason));
                    } finally {
                        runOnUiThread(() -> {
                            busy = false;
                            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                        });
                    }
                });
            });
        }


        @JavascriptInterface public void save(String filename, String data) {
            runOnUiThread(() -> {
                if (exportData != null) return;
                exportData = data;
                Intent picker = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                picker.setType(filename.endsWith(".zip") ? "application/zip" : "text/markdown");
                picker.putExtra(Intent.EXTRA_TITLE, filename);
                startActivityForResult(picker, EXPORT);
            });
        }

        @JavascriptInterface public String getCompanion() {
            return ServerBridge.loadConfig(MainActivity.this).toString();
        }

        @JavascriptInterface public String setCompanion(String baseUrl, String token) {
            try {
                ServerBridge.saveConfig(MainActivity.this, baseUrl, token);
                return new JSONObject().put("ok", true).toString();
            } catch (Exception e) {
                try {
                    return new JSONObject().put("ok", false).put("error", e.getMessage()).toString();
                } catch (Exception ignored) {
                    return "{\"ok\":false,\"error\":\"配置保存失败\"}";
                }
            }
        }

        private JSONObject buildAiConfigJson(SharedPreferences prefs) {
            JSONObject out = new JSONObject();
            try {
                String preset = prefs.getString("preset", "deepseek");
                String baseUrl = prefs.getString("base_url", "https://api.deepseek.com/v1");
                String model = prefs.getString("model", "deepseek-chat");
                String key = prefs.getString("api_key", "");
                boolean hasHost = baseUrl != null && !baseUrl.trim().isEmpty();
                boolean isLocal = false;
                try {
                    isLocal = hasHost && AiClient.isPrivateHost(new java.net.URL(baseUrl.trim()).getHost());
                } catch (Exception ignored) {}
                boolean configured = hasHost && model != null && !model.trim().isEmpty()
                        && (!key.trim().isEmpty() || isLocal);
                out.put("preset", preset)
                        .put("baseUrl", baseUrl)
                        .put("model", model)
                        .put("configured", configured)
                        .put("maskedKey", AiClient.maskKey(key));
            } catch (Exception ignored) {}
            return out;
        }

        @JavascriptInterface public String getAiConfig() {
            SharedPreferences prefs = getSharedPreferences("mozhou_ai", Context.MODE_PRIVATE);
            return buildAiConfigJson(prefs).toString();
        }

        @JavascriptInterface public String setAiConfig(String rawJson) {
            SharedPreferences prefs = getSharedPreferences("mozhou_ai", Context.MODE_PRIVATE);
            try {
                JSONObject req = new JSONObject(rawJson == null ? "{}" : rawJson);
                if (req.optBoolean("clear", false)) {
                    prefs.edit().clear().apply();
                    return new JSONObject().put("ok", true).put("config", buildAiConfigJson(prefs)).toString();
                }
                String preset = req.optString("preset", "deepseek").trim();
                String baseUrl = req.optString("baseUrl", "").trim().replaceAll("/+$", "");
                String model = req.optString("model", "").trim();
                String inputKey = req.optString("apiKey", "").trim();
                boolean keepKey = req.optBoolean("keepKey", true);

                AiClient.chatEndpoint(baseUrl);
                if (model.isEmpty()) throw new IOException("请填写模型名称（如 deepseek-chat）");
                String finalKey = !inputKey.isEmpty() ? inputKey : (keepKey ? prefs.getString("api_key", "") : "");
                boolean isLocal = AiClient.isPrivateHost(new java.net.URL(baseUrl).getHost());
                if (finalKey.trim().isEmpty() && !isLocal) {
                    throw new IOException("请填写 API Key");
                }
                prefs.edit()
                        .putString("preset", preset.isEmpty() ? "custom" : preset)
                        .putString("base_url", baseUrl)
                        .putString("model", model)
                        .putString("api_key", finalKey.trim())
                        .apply();
                return new JSONObject().put("ok", true).put("config", buildAiConfigJson(prefs)).toString();
            } catch (Exception e) {
                try {
                    return new JSONObject()
                            .put("ok", false)
                            .put("error", e.getMessage() != null ? e.getMessage() : "AI 配置保存失败")
                            .toString();
                } catch (Exception ignored) {
                    return "{\"ok\":false,\"error\":\"AI 配置保存失败\"}";
                }
            }
        }

        @JavascriptInterface public void aiAsk(String reqId, String rawPayload) {
            final AiClient.ActiveStream handle = new AiClient.ActiveStream();
            aiStreams.put(reqId, handle);
            networkPool.execute(() -> {
                try {
                    SharedPreferences prefs = getSharedPreferences("mozhou_ai", Context.MODE_PRIVATE);
                    JSONObject payload = new JSONObject(rawPayload == null ? "{}" : rawPayload);
                    String baseUrl = prefs.getString("base_url", "");
                    String model = prefs.getString("model", "");
                    String apiKey = prefs.getString("api_key", "");

                    JSONObject override = payload.optJSONObject("override");
                    if (override != null) {
                        baseUrl = override.optString("baseUrl", baseUrl).trim();
                        model = override.optString("model", model).trim();
                        String ovKey = override.optString("apiKey", "").trim();
                        if (!ovKey.isEmpty()) apiKey = ovKey;
                    }
                    if (model == null || model.trim().isEmpty()) {
                        throw new IOException("请先配置 AI 模型名称");
                    }
                    JSONObject body = payload.getJSONObject("body");
                    body.put("model", model.trim());
                    byte[] bodyBytes = body.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);

                    AiClient.streamChat(baseUrl, apiKey, bodyBytes, handle, rawLines -> {
                        if (handle.cancelled.get()) return;
                        try {
                            JSONObject env = new JSONObject()
                                    .put("id", reqId)
                                    .put("ok", true)
                                    .put("lines", rawLines);
                            emit("ai", env.toString());
                        } catch (Exception ignored) {}
                    });
                    if (!handle.cancelled.get()) {
                        JSONObject doneEnv = new JSONObject()
                                .put("id", reqId)
                                .put("ok", true)
                                .put("done", true);
                        emit("ai", doneEnv.toString());
                    }
                } catch (Exception e) {
                    if (!handle.cancelled.get()) {
                        try {
                            JSONObject errEnv = new JSONObject()
                                    .put("id", reqId)
                                    .put("ok", false)
                                    .put("error", e.getMessage() != null ? e.getMessage() : "AI 问答请求失败");
                            emit("ai", errEnv.toString());
                        } catch (Exception ignored) {}
                    }
                } finally {
                    aiStreams.remove(reqId);
                }
            });
        }

        @JavascriptInterface public void aiCancel(String reqId) {
            AiClient.ActiveStream active = aiStreams.remove(reqId);
            if (active != null) active.cancel();
        }

        @JavascriptInterface public void apiCall(String reqId, String method, String path, String body) {
            networkPool.execute(() -> {
                try {
                    String rawJson = ServerBridge.requestJson(MainActivity.this, method, path, body);
                    JSONObject envelope = new JSONObject()
                            .put("id", reqId)
                            .put("ok", true)
                            .put("raw", rawJson);
                    emit("api", envelope.toString());
                } catch (Exception e) {
                    try {
                        JSONObject envelope = new JSONObject()
                                .put("id", reqId)
                                .put("ok", false)
                                .put("error", e.getMessage() != null ? e.getMessage() : "请求电脑服务失败");
                        emit("api", envelope.toString());
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface public void cacheMedia(String reqId, String mediaPath, int available) {
            networkPool.execute(() -> {
                try {
                    String dataUrl = ServerBridge.fetchMediaAsDataUrl(MainActivity.this, mediaPath, available);
                    JSONObject envelope = new JSONObject()
                            .put("id", reqId)
                            .put("ok", true)
                            .put("raw", JSONObject.quote(dataUrl));
                    emit("api", envelope.toString());
                } catch (Exception e) {
                    try {
                        JSONObject envelope = new JSONObject()
                                .put("id", reqId)
                                .put("ok", false)
                                .put("error", e.getMessage() != null ? e.getMessage() : "下载配图失败");
                        emit("api", envelope.toString());
                    } catch (Exception ignored) {
                    }
                }
            });
        }

        @JavascriptInterface public String consumePendingIntent() {
            String current = pendingIntentPayload;
            pendingIntentPayload = null;
            return current == null ? "" : current;
        }

        @JavascriptInterface public boolean openExternal(String rawUri) {
            if (rawUri == null || rawUri.trim().isEmpty()) return false;
            final Uri parsed = Uri.parse(rawUri.trim());
            final String scheme = parsed.getScheme();
            if (!("obsidian".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme))) {
                return false;
            }
            final AtomicReference<Boolean> launched = new AtomicReference<>(false);
            Runnable task = () -> {
                try {
                    Intent viewIntent = new Intent(Intent.ACTION_VIEW, parsed);
                    startActivity(viewIntent);
                    launched.set(true);
                } catch (Exception ignored) {
                    launched.set(false);
                }
            };
            if (Looper.myLooper() == Looper.getMainLooper()) {
                task.run();
            } else {
                CountDownLatch latch = new CountDownLatch(1);
                runOnUiThread(() -> {
                    try {
                        task.run();
                    } finally {
                        latch.countDown();
                    }
                });
                try {
                    latch.await(1500, TimeUnit.MILLISECONDS);
                } catch (InterruptedException ignored) {
                    Thread.currentThread().interrupt();
                }
            }
            return Boolean.TRUE.equals(launched.get());
        }

        @JavascriptInterface public String readClipboard() {
            final AtomicReference<String> holder = new AtomicReference<>("");
            Runnable readerTask = () -> {
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    if (cm != null && cm.hasPrimaryClip()) {
                        ClipData clip = cm.getPrimaryClip();
                        if (clip != null && clip.getItemCount() > 0) {
                            CharSequence cs = clip.getItemAt(0).coerceToText(MainActivity.this);
                            if (cs != null) holder.set(cs.toString());
                        }
                    }
                } catch (Exception ignored) {
                }
            };
            if (Looper.myLooper() == Looper.getMainLooper()) {
                readerTask.run();
            } else {
                final CountDownLatch latch = new CountDownLatch(1);
                runOnUiThread(() -> {
                    try {
                        readerTask.run();
                    } finally {
                        latch.countDown();
                    }
                });
                try {
                    latch.await(1500, TimeUnit.MILLISECONDS);
                } catch (InterruptedException ignored) {
                }
            }
            return holder.get();
        }
    }

    @Override protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        Uri uri = result == RESULT_OK && data != null ? data.getData() : null;
        if (uri != null && !"content".equals(uri.getScheme())) uri = null;
        if (code == TEXT && documents != null) {
            documents.onReceiveValue(uri == null ? null : new Uri[]{uri});
            documents = null;
        } else if (code == MEDIA && uri != null) {
            receiveMedia(uri);

        } else if (code == EXPORT) {
            String encoded = exportData;
            exportData = null;
            if (uri == null || encoded == null) return;
            final Uri target = uri;
            worker.execute(() -> {
                try (OutputStream out = getContentResolver().openOutputStream(target, "wt")) {
                    if (out == null) throw new IOException();
                    out.write(Base64.decode(encoded, Base64.DEFAULT));
                    message("笔记已导出");
                } catch (Exception e) { message("保存失败，请检查可用空间和保存位置"); }
            });
        }
    }

    private void message(String text) {
        runOnUiThread(() -> Toast.makeText(this, text, Toast.LENGTH_SHORT).show());
    }

    private void emit(String type, String data) {
        runOnUiThread(() -> {
            if (isDestroyed()) return;
            browser.evaluateJavascript("window.mozhouEvent && window.mozhouEvent(" + JSONObject.quote(type) + "," + data + ")", null);
        });
    }

    @Override public void onBackPressed() {
        browser.evaluateJavascript("window.mozhouBack && window.mozhouBack()", handled -> {
            if (!"true".equals(handled)) moveTaskToBack(true);
        });
    }

    @Override protected void onDestroy() {
        for (AiClient.ActiveStream s : aiStreams.values()) s.cancel();
        aiStreams.clear();
        worker.shutdownNow();
        networkPool.shutdownNow();
        browser.destroy();
        super.onDestroy();
    }
}
