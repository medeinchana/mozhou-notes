package cn.mozhou.notes;

import android.content.Context;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.media.MediaMetadataRetriever;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.util.Base64;
import java.io.*;
import java.net.URL;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

final class MediaNote {
    interface Progress { void update(String label, int percent); }

    static JSONObject create(Context context, Uri document, String url, Progress progress) throws Exception {
        File cached = null;
        try {
            String title;
            if (document == null) {
                cached = File.createTempFile("media-", ".tmp", context.getCacheDir());
                download(url, cached, progress);
                document = Uri.fromFile(cached);
                title = Uri.parse(url).getLastPathSegment();
            } else {
                title = null;
                try (Cursor cursor = context.getContentResolver().query(document,
                        new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                    if (cursor != null && cursor.moveToFirst()) title = cursor.getString(0);
                }
            }
            if (title == null || title.isEmpty()) title = "音视频笔记";
            JSONObject note = new JSONObject().put("title", title.replaceFirst("\\.[a-zA-Z0-9]{2,5}$", ""));
            JSONArray frames = new JSONArray();
            progress.update("提取关键画面", 0);
            MediaMetadataRetriever media = new MediaMetadataRetriever();
            try {
                media.setDataSource(context, document);
                String rawDuration = media.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION);
                long duration = rawDuration == null ? 0 : Long.parseLong(rawDuration);
                note.put("seconds", duration / 1000);
                if ("yes".equals(media.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO))) {
                    capture(media, duration, frames);
                }
            } catch (RuntimeException unsupported) {
                // 部分录音可由 MediaExtractor 解码，但没有可用的元数据。
            } finally { media.release(); }
            note.put("frames", frames);
            progress.update("离线中文转写", 0);
            String text = "";
            try {
                text = OfflineSpeech.transcribe(context, document, percent -> progress.update("离线中文转写", percent));
            } catch (Exception failure) {
                if (frames.length() == 0) throw failure;
                note.put("warning", "音轨转写失败，已保留视频画面。");
            }
            if (text.trim().isEmpty()) {
                if (frames.length() == 0) throw new IOException("没有识别到中文语音或可用画面，请检查文件格式和音量。");
                if (!note.has("warning")) note.put("warning", "没有识别到中文语音，已保留视频画面。");
            }
            return note.put("text", text);
        } finally {
            if (cached != null) cached.delete();
        }
    }

    private static void capture(MediaMetadataRetriever media, long duration, JSONArray frames) throws JSONException {
        String w = media.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH);
        String h = media.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT);
        if (w == null || h == null) return;
        int width = Integer.parseInt(w), height = Integer.parseInt(h);
        float scale = Math.min(1f, 680f / Math.max(width, height));
        int count = (int)Math.max(1, Math.min(6, 1 + duration / 30000));
        for (int i = 0; i < count; i++) {
            long time = duration * (2 * i + 1) / (2 * count);
            int targetWidth = Math.round(scale * width), targetHeight = Math.round(scale * height);
            Bitmap bitmap;
            if (android.os.Build.VERSION.SDK_INT >= 27) {
                bitmap = media.getScaledFrameAtTime(time * 1000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC,
                        targetWidth, targetHeight);
            } else {
                Bitmap original = media.getFrameAtTime(time * 1000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC);
                if (original == null) continue;
                bitmap = Bitmap.createScaledBitmap(original, targetWidth, targetHeight, true);
                if (original != bitmap) original.recycle();
            }
            if (bitmap == null) continue;
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            bitmap.compress(Bitmap.CompressFormat.JPEG, 78, bytes);
            bitmap.recycle();
            frames.put(new JSONObject().put("seconds", time / 1000)
                    .put("src", "data:image/jpeg;base64," + Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP)));
        }
    }

    private static void download(String address, File target, Progress progress) throws IOException {
        URL url = new URL(address);
        for (int redirects = 0; redirects <= 4; redirects++) {
            if (!"https".equals(url.getProtocol()) || url.getUserInfo() != null) throw new IOException("只支持 HTTPS 音视频直链。");
            HttpsURLConnection connection = (HttpsURLConnection) url.openConnection();
            try {
                connection.setInstanceFollowRedirects(false);
                connection.setConnectTimeout(15000);
                connection.setReadTimeout(30000);
                int status = connection.getResponseCode();
                if (status >= 300 && status < 400 && connection.getHeaderField("Location") != null) {
                    url = new URL(url, connection.getHeaderField("Location"));
                    continue;
                }
                String type = connection.getContentType();
                if (status != 200 || (type != null && !(type.startsWith("video/") || type.startsWith("audio/") || type.startsWith("application/octet-stream")))) {
                    throw new IOException("无法直接读取音视频。平台分享页请先将视频保存到手机，再从本地导入。");
                }
                long total = connection.getContentLengthLong(), size = 0;
                long limit = Math.min(1024L * 1024 * 1024, target.getParentFile().getUsableSpace() - 256L * 1024 * 1024);
                try (InputStream in = connection.getInputStream(); OutputStream out = new FileOutputStream(target)) {
                    int previous = -1;
                    byte[] buffer = new byte[65536];
                    for (int n; (n = in.read(buffer)) != -1; ) {
                        size += n;
                        if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException();
                        if (size > limit || total > limit) throw new IOException("直链文件超过 1 GB 或设备空间不足，请改用本地导入。");
                        out.write(buffer, 0, n);
                        int percent = total > 0 ? (int)(size * 100 / total) : 0;
                        if (percent != previous) progress.update("下载音视频", percent);
                        previous = percent;
                    }
                }
                return;
            } finally { connection.disconnect(); }
        }
        throw new IOException("链接跳转次数过多，请检查直链。");
    }
}
