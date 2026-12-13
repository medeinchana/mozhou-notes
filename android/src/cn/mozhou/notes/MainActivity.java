package cn.mozhou.notes;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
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
    private static final int MEDIA = 1, TEXT = 2, EXPORT = 3;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final ExecutorService networkPool = Executors.newFixedThreadPool(4);
    private WebView browser;
    private ValueCallback<Uri[]> documents;
    private String exportData;
    private boolean busy;
    private volatile String pendingIntentPayload;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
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

    private final class Bridge {
        @JavascriptInterface public void pickMedia() {
            runOnUiThread(() -> {
                if (busy) return;
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                picker.setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"video/*", "audio/*"});
                startActivityForResult(picker, MEDIA);
            });
        }

        @JavascriptInterface public void download(String url) {
            runOnUiThread(() -> process(null, url));
        }

        @JavascriptInterface public void refine(String endpoint, String model, String key, String style, String input) {
            worker.execute(() -> {
                try {
                    String text = NoteWriter.write(endpoint, model, key, style, input);
                    emit("written", JSONObject.quote(text));
                } catch (Exception e) {
                    emit("error", JSONObject.quote(e instanceof IOException ? e.getMessage() : "无法读取模型返回的笔记"));
                }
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

        @JavascriptInterface public void cacheMedia(String reqId, String mediaPath) {
            networkPool.execute(() -> {
                try {
                    String dataUrl = ServerBridge.fetchMediaAsDataUrl(MainActivity.this, mediaPath);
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
            process(uri, null);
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

    private void process(Uri document, String url) {
        if (busy) return;
        busy = true;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        emit("progress", "[\"准备媒体\",0]");
        worker.execute(() -> {
            try {
                JSONObject result = MediaNote.create(this, document, url,
                        (label, percent) -> emit("progress", "[" + JSONObject.quote(label) + "," + percent + "]"));
                emit("note", result.toString());
            } catch (Exception | LinkageError error) {
                String detail = error.getMessage();
                emit("error", JSONObject.quote(detail == null ? "手机无法解析该文件，请尝试其他音视频。" : detail));
            } finally {
                runOnUiThread(() -> {
                    busy = false;
                    getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                });
            }
        });
    }

    @Override public void onBackPressed() {
        browser.evaluateJavascript("window.mozhouBack && window.mozhouBack()", handled -> {
            if (!"true".equals(handled)) moveTaskToBack(true);
        });
    }

    @Override protected void onDestroy() {
        worker.shutdownNow();
        networkPool.shutdownNow();
        browser.destroy();
        super.onDestroy();
    }
}
