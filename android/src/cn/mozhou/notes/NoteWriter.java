package cn.mozhou.notes;

import java.io.*;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.HttpsURLConnection;
import org.json.*;

// 仅在用户选择“发送文字并生成”后请求该用户设置的兼容接口。
final class NoteWriter {
    static String write(String endpoint, String model, String key, String style, String input) throws Exception {
        URL base = new URL(endpoint);
        if (!"https".equals(base.getProtocol()) || base.getUserInfo() != null || base.getQuery() != null || base.getRef() != null) {
            throw new IOException("请填写 HTTPS 接口根地址，例如 https://api.openai.com/v1");
        }
        URL target = new URL(endpoint.replaceAll("/+$", "") + "/chat/completions");
        JSONArray messages = new JSONArray()
                .put(new JSONObject().put("role", "system").put("content", "你是墨舟笔记编辑。仅按原文整理，不编造事实。输出中文 Markdown 正文。" + style))
                .put(new JSONObject().put("role", "user").put("content", input));
        byte[] body = new JSONObject().put("model", model).put("messages", messages).toString().getBytes(StandardCharsets.UTF_8);
        HttpsURLConnection request = (HttpsURLConnection)target.openConnection();
        try {
            request.setInstanceFollowRedirects(false);
            request.setConnectTimeout(20000);
            request.setReadTimeout(150000);
            request.setRequestMethod("POST");
            request.setRequestProperty("Content-Type", "application/json");
            request.setRequestProperty("Authorization", "Bearer " + key);
            request.setDoOutput(true);
            request.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = request.getOutputStream()) { out.write(body); }
            int status = request.getResponseCode();
            if (status != 200) throw new IOException("模型请求失败（HTTP " + status + "），请检查地址、模型名称和密钥。");
            try (BufferedReader reader = new BufferedReader(new InputStreamReader(request.getInputStream(), StandardCharsets.UTF_8))) {
                StringBuilder result = new StringBuilder();
                for (String line; (line = reader.readLine()) != null;) {
                    if (result.length() + line.length() > 4000000) throw new IOException("返回内容过长");
                    result.append(line);
                }
                String text = new JSONObject(result.toString()).getJSONArray("choices").getJSONObject(0)
                        .getJSONObject("message").getString("content").trim();
                if (text.isEmpty()) throw new IOException("模型未返回可用文字");
                return text;
            }
        } finally { request.disconnect(); }
    }
}
