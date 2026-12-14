package cn.mozhou.notes;

import java.io.IOException;
import java.net.ConnectException;
import java.net.SocketTimeoutException;
import java.net.UnknownHostException;
import javax.net.ssl.SSLHandshakeException;

public final class LinkTransportTest {
    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    public static void main(String[] args) throws Exception {
        String relay = "https://relay.example.org", direct = "http://100.77.1.2:38485";
        for (String root : new String[]{relay, direct}) {
            check(root.equals(LinkTransport.endpoint(root)));
            check(root.equals(LinkTransport.endpoint(root + "/")));
        }
        for (String invalid : new String[]{relay + "//", relay + "/host", relay + "?q=x", direct + "#x",
                "http://relay.example.org", "https://name@relay.example.org", "http://100.128.1.2:38485"}) {
            try {
                LinkTransport.endpoint(invalid);
                throw new AssertionError("Unexpected endpoint");
            } catch (IOException expected) { }
        }
        String privateValue = "sensitive.example.org";
        String both = LinkTransport.failure(relay, new UnknownHostException(privateValue),
                direct, new ConnectException(privateValue)).getMessage();
        check(both.contains("中继") && both.contains("解析") && both.contains("Tailscale"));
        check(!both.contains(privateValue));
        String reversed = LinkTransport.failure(direct, new SocketTimeoutException(),
                relay, new SSLHandshakeException(privateValue)).getMessage();
        check(reversed.contains("超时") && reversed.contains("证书") && !reversed.contains(privateValue));
        String expired = LinkTransport.failure(relay, new IOException("配对码已失效"), "", null).getMessage();
        check(expired.contains("配对码已失效") && !expired.contains("Tailscale"));
        System.out.println("PASS endpoint restrictions, encrypted route error attribution and redaction");
    }
}
