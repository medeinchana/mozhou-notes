package cn.mozhou.notes;

import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

public final class AiClientTest {
    private static void check(boolean ok, String msg) {
        if (!ok) throw new AssertionError(msg);
    }

    public static void main(String[] args) throws Exception {
        check("https://api.deepseek.com/v1/chat/completions".equals(AiClient.chatEndpoint("https://api.deepseek.com")), "root url");
        check("https://api.deepseek.com/v1/chat/completions".equals(AiClient.chatEndpoint("https://api.deepseek.com/v1/")), "v1 url");
        check("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions".equals(
                AiClient.chatEndpoint("https://dashscope.aliyuncs.com/compatible-mode/v1")), "dashscope url");
        check("sk-••••6789".equals(AiClient.maskKey("sk-123456789")), "mask key");

        try {
            AiClient.chatEndpoint("http://api.deepseek.com/v1");
            throw new AssertionError("Public HTTP must be rejected");
        } catch (IOException expected) {
            check(expected.getMessage().contains("HTTPS"), "https error message");
        }

        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        int port = server.getAddress().getPort();

        server.createContext("/v1/chat/completions", exchange -> {
            try (java.io.InputStream reqBody = exchange.getRequestBody()) {
                byte[] buf = new byte[1024];
                while (reqBody.read(buf) != -1) {}
            }
            String auth = exchange.getRequestHeaders().getFirst("Authorization");
            if (!"Bearer sk-test-secret".equals(auth)) {
                byte[] err = "{\"error\":{\"message\":\"Invalid API key\"}}".getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().add("Content-Type", "application/json");
                exchange.sendResponseHeaders(401, err.length);
                try (OutputStream os = exchange.getResponseBody()) {
                    os.write(err);
                }
                return;
            }
            exchange.getResponseHeaders().add("Content-Type", "text/event-stream; charset=UTF-8");
            exchange.sendResponseHeaders(200, 0);
            try (OutputStream os = exchange.getResponseBody()) {
                String[] lines = {
                    "data: {\"choices\":[{\"delta\":{\"content\":\"你好\"}}]}\n\n",
                    "data: {\"choices\":[{\"delta\":{\"content\":\"，世界\"}}]}\n\n",
                    "data: [DONE]\n\n"
                };
                for (String l : lines) {
                    os.write(l.getBytes(StandardCharsets.UTF_8));
                    os.flush();
                }
            }
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + port + "/v1";
            List<String> batches = new ArrayList<>();
            AiClient.streamChat(
                    base,
                    "sk-test-secret",
                    "{\"model\":\"deepseek-chat\",\"stream\":true}".getBytes(StandardCharsets.UTF_8),
                    new AiClient.ActiveStream(),
                    batches::add
            );
            String combined = String.join("\n", batches);
            check(combined.contains("你好") && combined.contains("，世界") && combined.contains("[DONE]"), "SSE stream batches");

            try {
                AiClient.streamChat(
                        base,
                        "sk-wrong",
                        "{}".getBytes(StandardCharsets.UTF_8),
                        new AiClient.ActiveStream(),
                        batches::add
                );
                throw new AssertionError("401 should throw");
            } catch (IOException expected) {
                check(expected.getMessage().contains("401") && expected.getMessage().contains("Invalid API key"), "401 message");
            }
        } finally {
            server.stop(0);
        }
        System.out.println("PASS direct mobile AI SSE streaming, key masking, 401 attribution and HTTPS enforcement");
    }
}
