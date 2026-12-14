package cn.mozhou.notes;

import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

/** 原文件经小缓冲直接送到已配对电脑，手机不再复制一份。 */
final class MultipartUpload {
    interface Progress { void report(int percent); }
    private static final int CHUNK = 65536;

    static String send(String base, String token, String name, long length, InputStream input, Progress progress) throws IOException {
        String safe = name.replaceAll("[\\p{Cntrl}\"/\\\\]", "_").trim();
        if (!safe.matches("(?i).+\\.(mp4|mkv|webm|mov|flv|mp3|m4a|wav|flac|aac|ogg)"))
            throw new IOException("请选择支持的音视频文件，如 MP4、MOV、MP3 或 M4A");
        if (length == 0 || input == null) throw new IOException("文件为空或暂时无法读取，请重新选择");
        String boundary = "mozhou-" + UUID.randomUUID();
        byte[] head = ("--" + boundary + "\r\nContent-Disposition: form-data; name=\"file\"; filename=\"" +
                safe + "\"\r\nContent-Type: application/octet-stream\r\n\r\n").getBytes(StandardCharsets.UTF_8);
        byte[] tail = ("\r\n--" + boundary + "--\r\n").getBytes(StandardCharsets.UTF_8);
        HttpURLConnection conn = (HttpURLConnection) new URL(base + "/api/upload").openConnection();
        try {
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(120000);
            conn.setRequestMethod("POST");
            conn.setRequestProperty("X-Mozhou-Token", token);
            conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
            conn.setDoOutput(true);
            if (length > 0) conn.setFixedLengthStreamingMode(length + head.length + tail.length);
            else conn.setChunkedStreamingMode(CHUNK);
            byte[] buffer = new byte[CHUNK];
            try (OutputStream out = conn.getOutputStream()) {
                out.write(head);
                long written = 0;
                int last = 0, count;
                while ((count = input.read(buffer)) != -1) {
                    if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException();
                    out.write(buffer, 0, count);
                    written += count;
                    if (length > 0) {
                        int step = (int) Math.min(99, written * 100 / length);
                        if (step > last) progress.report(last = step);
                    }
                }
                if (written == 0 || (length > 0 && written != length)) throw new IOException("文件读取不完整，请重新选择");
                out.write(tail);
            }
            int status = conn.getResponseCode();
            if (status < 200 || status >= 300) throw new IOException("电脑未接收文件，请检查配对和网络（HTTP " + status + "）");
            try (InputStream in = conn.getInputStream()) {
                ByteArrayOutputStream bytes = new ByteArrayOutputStream();
                int n;
                while ((n = in.read(buffer)) != -1) {
                    if (bytes.size() + n > CHUNK) throw new IOException("电脑响应异常");
                    bytes.write(buffer, 0, n);
                }
                return bytes.toString("UTF-8");
            }
        } finally { conn.disconnect(); }
    }
}
