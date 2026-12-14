package cn.mozhou.notes;

import com.sun.net.httpserver.HttpServer;
import java.io.*;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.concurrent.atomic.AtomicInteger;

public final class TransferTest {
    static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    static void testLegacyFiles(Path root) throws Exception {
        Path model = Files.createDirectories(root.resolve(SpeechFiles.MODEL).resolve("conf"));
        Files.write(model.resolve("old.model"), new byte[127]);
        Path note = Files.write(root.resolve("notes.json"), new byte[30]);
        Path unrelated = Files.write(root.resolve("other.tmp"), new byte[17]);
        Files.write(root.resolve("media--345.tmp"), new byte[512]);
        check(SpeechFiles.modelBytes(root.toFile(), false) == 127);
        check(SpeechFiles.temporaryBytes(root.toFile(), false, Long.MAX_VALUE) == 512);
        check(SpeechFiles.temporaryBytes(root.toFile(), true, Long.MAX_VALUE) == 0);
        SpeechFiles.modelBytes(root.toFile(), true);
        check(!Files.exists(model) && Files.size(note) == 30 && Files.size(unrelated) == 17);
        Files.delete(note);
        Files.delete(unrelated);
        Files.delete(root);
    }

    public static void main(String[] args) throws Exception {
        testLegacyFiles(Files.createTempDirectory(Path.of(args[0]), "legacy-"));
        System.out.println("PASS old speech files cleaned without touching unrelated data");
        byte[] data = new byte[2 * 1024 * 1024 + 1];
        Arrays.fill(data, (byte) 71);
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        AtomicInteger requests = new AtomicInteger();
        server.createContext("/api/upload", e -> {
            int index = requests.incrementAndGet();
            var headers = e.getRequestHeaders();
            check("POST".equals(e.getRequestMethod()) && "test".equals(headers.getFirst("X-Mozhou-Token")));
            var body = e.getRequestBody().readAllBytes();
            if (index == 1) check(Integer.parseInt(headers.getFirst("Content-Length")) == body.length);
            if (index == 2) check("chunked".equals(headers.getFirst("Transfer-Encoding")));
            String boundary = "--" + headers.getFirst("Content-Type").split("boundary=")[1];
            String text = new String(body, StandardCharsets.UTF_8);
            check(text.startsWith(boundary + "\r\n") && text.endsWith("\r\n" + boundary + "--\r\n"));
            check(text.contains("name=\"file\"; filename=\"课程___.mp4\""));
            int start = text.indexOf("\r\n\r\n") + 4;
            check(text.substring(start, text.lastIndexOf("\r\n" + boundary)).equals("G".repeat(data.length)));
            if (index == 3) e.getResponseHeaders().set("Location", "/api/upload");
            e.sendResponseHeaders(index == 3 ? 307 : index == 4 ? 403 : 200, 2);
            try (var out = e.getResponseBody()) { out.write("{}".getBytes(StandardCharsets.UTF_8)); }
        });
        server.start();
        String base = "http://127.0.0.1:" + server.getAddress().getPort();
        try {
            for (int i = 1; i <= 4; i++) {
                AtomicInteger last = new AtomicInteger();
                try {
                    String result = MultipartUpload.send(base, "test", "课程\r\n\".mp4", i == 2 ? -1 : data.length,
                            new ByteArrayInputStream(data), n -> check(n > last.getAndSet(n) && n < 100));
                    check(i < 3 && result.equals("{}") && last.get() == (i == 1 ? 99 : 0));
                } catch (IOException e) {
                    check(i >= 3 && e.getMessage().contains(i == 3 ? "307" : "403"));
                }
            }
            try {
                MultipartUpload.send(base, "test", "test.txt", 2, new ByteArrayInputStream(data), n -> {});
                throw new AssertionError();
            } catch (IOException expected) { check(requests.get() == 4); }
            System.out.println("PASS fixed and unknown size multipart, progress, redirects, forbidden and unsupported input");
        } finally { server.stop(0); }
        if (args.length > 1) {
            if (!args[1].matches("http://127\\.0\\.0\\.1:[0-9]+")) throw new IllegalArgumentException();
            String reply = MultipartUpload.send(args[1], "test", "样例课程.mp4", data.length, new ByteArrayInputStream(data), n -> {});
            check(reply.contains("/uploads/") && reply.contains(String.valueOf(data.length)));
            System.out.println("PASS real desktop upload " + reply);
        }
    }
}
