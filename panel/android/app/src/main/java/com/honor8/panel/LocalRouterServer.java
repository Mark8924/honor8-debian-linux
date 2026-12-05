package com.honor8.panel;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Log;

import com.jcraft.jsch.ChannelExec;
import com.jcraft.jsch.JSch;
import com.jcraft.jsch.Session;

import org.bouncycastle.jce.provider.BouncyCastleProvider;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.Security;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Embedded Android Dual-Route Smart Proxy (Campus LAN Priority + Restricted Aliyun SSH Relay).
 * Supports HTTP/1.1, Server-Sent Events (SSE), and full-duplex WebSocket PTY tunneling.
 */
public final class LocalRouterServer {
    private static final String TAG = "Honor8Router";
    private static final String PREFS = "honor8_router_prefs";
    private static final String KEY_LAST_LAN_IP = "last_lan_ip";

    static {
        try {
            Security.removeProvider(BouncyCastleProvider.PROVIDER_NAME);
            Security.addProvider(new BouncyCastleProvider());
        } catch (Throwable ignored) {
        }
    }

    private final Context appContext;
    private final SharedPreferences prefs;
    private final SecureRandom random = new SecureRandom();

    private final String token;
    private final int phonePort;
    private final String aliyunHost;
    private final int aliyunPort;
    private final String aliyunUser;
    private final int aliyunRemotePort;
    private final String aliyunHostKey;
    private final byte[] viewerPrivateKey;

    private final Object stateLock = new Object();
    private final Object sshLock = new Object();

    private volatile String mode = "auto"; // auto | lan | aliyun
    private volatile String activeRoute = "offline"; // lan | aliyun | offline
    private volatile int switchCount = 0;

    private volatile String lanIp;
    private volatile String relayUpdatedAt = null;
    private volatile boolean lanOk = false;
    private volatile Integer lanRttMs = null;
    private volatile String lanErr = null;

    private volatile boolean aliyunOk = false;
    private volatile Integer aliyunRttMs = null;
    private volatile String aliyunErr = null;
    private volatile double lastProbeAt = 0;

    private Session sshSession = null;
    private volatile int aliyunLocalPort = -1;

    private ServerSocket serverSocket;
    private volatile int listenPort = -1;
    private volatile boolean running = false;

    private final ExecutorService clientPool = Executors.newCachedThreadPool();
    private final ScheduledExecutorService scheduler = Executors.newSingleThreadScheduledExecutor();
    private final ExecutorService tunnelStarter = Executors.newSingleThreadExecutor();

    public LocalRouterServer(Context context) throws Exception {
        this.appContext = context.getApplicationContext();
        this.prefs = appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE);

        String rawCfg = readAssetText(appContext, "panel_config.json");
        JSONObject cfg = new JSONObject(rawCfg);
        this.token = cfg.getString("token").trim();
        this.phonePort = cfg.optInt("phone_port", 8899);
        this.aliyunHost = cfg.getString("aliyun_host").trim();
        this.aliyunPort = cfg.optInt("aliyun_port", 22);
        this.aliyunUser = cfg.getString("aliyun_user").trim();
        this.aliyunRemotePort = cfg.optInt("aliyun_remote_port", 22899);
        this.aliyunHostKey = cfg.getString("aliyun_host_key").trim();
        this.viewerPrivateKey = cfg.getString("viewer_private_key").getBytes(StandardCharsets.UTF_8);

        String savedIp = prefs.getString(KEY_LAST_LAN_IP, null);
        String defaultIp = cfg.optString("default_lan_ip", "");
        this.lanIp = isPrivateIpv4(savedIp) ? savedIp : (isPrivateIpv4(defaultIp) ? defaultIp : null);
    }

    private static final int PREFERRED_LISTEN_PORT = 18899;

    public int start() throws IOException {
        if (running) return listenPort;
        InetAddress loopback = InetAddress.getByName("127.0.0.1");
        try {
            serverSocket = new ServerSocket(PREFERRED_LISTEN_PORT, 64, loopback);
        } catch (IOException busy) {
            serverSocket = new ServerSocket(0, 64, loopback);
        }
        listenPort = serverSocket.getLocalPort();
        running = true;

        // Accept HTTP/SSE/WS connections from WebView
        Thread acceptThread = new Thread(this::acceptLoop, "honor8-proxy-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();

        // Start Aliyun SSH tunnel in background immediately
        tunnelStarter.execute(this::ensureSshTunnel);

        // Quick initial LAN probe (fast ~1.5s max) + periodic dual-route probing every 15s
        scheduler.scheduleWithFixedDelay(this::safeProbe, 0, 15, TimeUnit.SECONDS);
        return listenPort;
    }

    public void stop() {
        running = false;
        try {
            if (serverSocket != null) serverSocket.close();
        } catch (IOException ignored) {
        }
        scheduler.shutdownNow();
        tunnelStarter.shutdownNow();
        clientPool.shutdownNow();
        closeSshSession();
    }

    public int getListenPort() {
        return listenPort;
    }

    public void probeAsync() {
        scheduler.execute(this::safeProbe);
    }

    private void safeProbe() {
        try {
            probeNow();
        } catch (Throwable t) {
            Log.w(TAG, "probe failed: " + t.getMessage());
        }
    }

    private void closeSshSession() {
        synchronized (sshLock) {
            if (sshSession != null) {
                try {
                    sshSession.disconnect();
                } catch (Throwable ignored) {
                }
                sshSession = null;
            }
            aliyunLocalPort = -1;
        }
    }

    private boolean ensureSshTunnel() {
        synchronized (sshLock) {
            if (sshSession != null && sshSession.isConnected() && aliyunLocalPort > 0) {
                return true;
            }
            closeSshSession();
            try {
                JSch jsch = new JSch();
                jsch.addIdentity("honor8-viewer", viewerPrivateKey, null, null);
                String knownHosts = aliyunHost + " " + aliyunHostKey + "\n";
                jsch.setKnownHosts(new ByteArrayInputStream(knownHosts.getBytes(StandardCharsets.UTF_8)));

                Session session = jsch.getSession(aliyunUser, aliyunHost, aliyunPort);
                session.setConfig("StrictHostKeyChecking", "yes");
                session.setConfig("server_host_key", "ssh-ed25519");
                session.setConfig("PreferredAuthentications", "publickey");
                session.setServerAliveInterval(15000);
                session.setServerAliveCountMax(2);
                session.connect(6000);

                int boundPort = session.setPortForwardingL("127.0.0.1", 0, "127.0.0.1", aliyunRemotePort);
                sshSession = session;
                aliyunLocalPort = boundPort;
                Log.i(TAG, "Aliyun SSH relay ready on 127.0.0.1:" + boundPort);
                return true;
            } catch (Throwable t) {
                aliyunErr = t.getMessage();
                Log.w(TAG, "Aliyun SSH connect error: " + t.getMessage());
                closeSshSession();
                return false;
            }
        }
    }

    private void refreshLanIpFromAliyun() {
        Session session;
        synchronized (sshLock) {
            session = sshSession;
        }
        if (session == null || !session.isConnected()) return;
        ChannelExec ch = null;
        try {
            ch = (ChannelExec) session.openChannel("exec");
            ch.setCommand("status");
            InputStream in = ch.getInputStream();
            ch.connect(3500);
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[1024];
            long deadline = System.currentTimeMillis() + 3500;
            while (System.currentTimeMillis() < deadline) {
                while (in.available() > 0) {
                    int r = in.read(buf);
                    if (r < 0) break;
                    baos.write(buf, 0, r);
                }
                if (ch.isClosed()) break;
                Thread.sleep(30);
            }
            String jsonStr = baos.toString(StandardCharsets.UTF_8.name()).trim();
            if (!jsonStr.isEmpty()) {
                JSONObject obj = new JSONObject(jsonStr);
                String ip = obj.optString("lan_ip", "").trim();
                String upd = obj.optString("updated_at", null);
                if (isPrivateIpv4(ip)) {
                    synchronized (stateLock) {
                        this.lanIp = ip;
                        this.relayUpdatedAt = upd;
                    }
                    prefs.edit().putString(KEY_LAST_LAN_IP, ip).apply();
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "refreshLanIpFromAliyun: " + t.getMessage());
        } finally {
            if (ch != null) {
                try {
                    ch.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static final class PingResult {
        final boolean ok;
        final Integer rttMs;
        final String err;
        PingResult(boolean ok, Integer rttMs, String err) {
            this.ok = ok;
            this.rttMs = rttMs;
            this.err = err;
        }
    }

    private PingResult verifyEndpoint(String host, int port, int timeoutMs) {
        if (host == null || host.isEmpty() || port <= 0) {
            return new PingResult(false, null, "未配置地址");
        }
        byte[] nonceBytes = new byte[12];
        random.nextBytes(nonceBytes);
        String nonce = bytesToHex(nonceBytes);
        String expectedSig;
        try {
            expectedSig = hmacSha256Hex(token, "honor8-ping:" + nonce);
        } catch (Exception e) {
            return new PingResult(false, null, e.getMessage());
        }

        long t0 = System.nanoTime();
        try (Socket s = new Socket()) {
            s.connect(new InetSocketAddress(host, port), timeoutMs);
            s.setSoTimeout(timeoutMs);
            s.setTcpNoDelay(true);
            String req = "GET /api/ping?nonce=" + nonce + " HTTP/1.1\r\n"
                    + "Host: " + host + ":" + port + "\r\n"
                    + "Connection: close\r\n\r\n";
            s.getOutputStream().write(req.getBytes(StandardCharsets.US_ASCII));
            s.getOutputStream().flush();

            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[2048];
            int n;
            while ((n = s.getInputStream().read(buf)) != -1 && baos.size() < 8192) {
                baos.write(buf, 0, n);
            }
            int rtt = (int) Math.round((System.nanoTime() - t0) / 1_000_000.0);
            String raw = baos.toString(StandardCharsets.UTF_8.name());
            int sep = raw.indexOf("\r\n\r\n");
            if (sep < 0) return new PingResult(false, null, "无效响应");
            String statusLine = raw.substring(0, raw.indexOf("\r\n"));
            if (!statusLine.contains(" 200 ")) return new PingResult(false, null, statusLine);
            JSONObject data = new JSONObject(raw.substring(sep + 4).trim());
            String sig = data.optString("sig", "");
            if (data.optBoolean("ok", false) && MessageDigest.isEqual(
                    sig.getBytes(StandardCharsets.US_ASCII),
                    expectedSig.getBytes(StandardCharsets.US_ASCII))) {
                return new PingResult(true, rtt, null);
            }
            return new PingResult(false, null, "HMAC 签名校验失败");
        } catch (Exception exc) {
            return new PingResult(false, null, exc.getMessage());
        }
    }

    public JSONObject probeNow() {
        // 1. Probe current known LAN IP immediately (fast path on campus Wi-Fi!)
        String curLan = this.lanIp;
        PingResult lanRes = (curLan != null)
                ? verifyEndpoint(curLan, phonePort, 1500)
                : new PingResult(false, null, "等待发现内网 IP");

        // 2. Ensure Aliyun SSH tunnel & refresh latest LAN IP from Aliyun
        boolean sshReady = ensureSshTunnel();
        if (sshReady) {
            refreshLanIpFromAliyun();
            // If Aliyun reported a NEW LAN IP and old LAN failed, re-probe the new IP immediately!
            String updatedLan = this.lanIp;
            if (!lanRes.ok && updatedLan != null && !updatedLan.equals(curLan)) {
                lanRes = verifyEndpoint(updatedLan, phonePort, 1600);
            }
        }

        // 3. Probe Aliyun relay tunnel endpoint
        PingResult aliRes = (sshReady && aliyunLocalPort > 0)
                ? verifyEndpoint("127.0.0.1", aliyunLocalPort, 3500)
                : new PingResult(false, null, aliyunErr != null ? aliyunErr : "SSH 中继未连接");
        if (!aliRes.ok && sshReady) {
            closeSshSession();
        }

        synchronized (stateLock) {
            this.lanOk = lanRes.ok;
            this.lanRttMs = lanRes.rttMs;
            this.lanErr = lanRes.err;
            this.aliyunOk = aliRes.ok;
            this.aliyunRttMs = aliRes.rttMs;
            this.aliyunErr = aliRes.err;
            this.lastProbeAt = System.currentTimeMillis() / 1000.0;
            recomputeActiveLocked();
            return buildStatusJsonLocked();
        }
    }

    private void recomputeActiveLocked() {
        String prev = this.activeRoute;
        String next;
        if ("lan".equals(mode)) {
            next = lanOk ? "lan" : "offline";
        } else if ("aliyun".equals(mode)) {
            next = aliyunOk ? "aliyun" : "offline";
        } else {
            if (lanOk) next = "lan";
            else if (aliyunOk) next = "aliyun";
            else next = "offline";
        }
        if (!"offline".equals(prev) && !"offline".equals(next) && !prev.equals(next)) {
            switchCount++;
        }
        this.activeRoute = next;
    }

    private void markRouteResult(String routeName, boolean ok) {
        synchronized (stateLock) {
            if ("lan".equals(routeName)) lanOk = ok;
            else if ("aliyun".equals(routeName)) aliyunOk = ok;
            recomputeActiveLocked();
        }
    }

    private JSONObject buildStatusJsonLocked() {
        JSONObject root = new JSONObject();
        try {
            root.put("managed", true);
            root.put("client", "android-apk");
            root.put("mode", mode);
            root.put("active_route", activeRoute);
            root.put("switch_count", switchCount);
            root.put("relay_updated_at", relayUpdatedAt != null ? relayUpdatedAt : JSONObject.NULL);
            root.put("last_probe_at", lastProbeAt);

            JSONObject lan = new JSONObject();
            lan.put("ok", lanOk);
            lan.put("ip", lanIp != null ? lanIp : JSONObject.NULL);
            lan.put("port", phonePort);
            lan.put("rtt_ms", lanRttMs != null ? lanRttMs : JSONObject.NULL);
            lan.put("error", lanErr != null ? lanErr : JSONObject.NULL);
            root.put("lan", lan);

            JSONObject ali = new JSONObject();
            ali.put("ok", aliyunOk);
            ali.put("host", aliyunHost);
            ali.put("port", aliyunRemotePort);
            ali.put("local_port", aliyunLocalPort);
            ali.put("rtt_ms", aliyunRttMs != null ? aliyunRttMs : JSONObject.NULL);
            ali.put("error", aliyunErr != null ? aliyunErr : JSONObject.NULL);
            root.put("aliyun", ali);
        } catch (Exception ignored) {
        }
        return root;
    }

    public JSONObject getStatusJson() {
        synchronized (stateLock) {
            return buildStatusJsonLocked();
        }
    }

    private static final class Upstream {
        final String name;
        final String host;
        final int port;
        Upstream(String name, String host, int port) {
            this.name = name;
            this.host = host;
            this.port = port;
        }
    }

    private List<Upstream> candidateUpstreams() {
        List<Upstream> list = new ArrayList<>(2);
        Upstream lan = (lanIp != null) ? new Upstream("lan", lanIp, phonePort) : null;
        if (aliyunLocalPort <= 0 && ("aliyun".equals(mode) || !lanOk)) {
            ensureSshTunnel();
        }
        Upstream ali = (aliyunLocalPort > 0) ? new Upstream("aliyun", "127.0.0.1", aliyunLocalPort) : null;

        if ("lan".equals(mode)) {
            if (lan != null) list.add(lan);
        } else if ("aliyun".equals(mode)) {
            if (ali != null) list.add(ali);
        } else {
            if ("aliyun".equals(activeRoute)) {
                if (ali != null) list.add(ali);
                if (lan != null) list.add(lan);
            } else {
                if (lan != null) list.add(lan);
                if (ali != null) list.add(ali);
            }
        }
        return list;
    }

    private void acceptLoop() {
        while (running) {
            try {
                Socket client = serverSocket.accept();
                clientPool.execute(() -> handleClient(client));
            } catch (IOException e) {
                if (running) Log.w(TAG, "accept error: " + e.getMessage());
            }
        }
    }

    private void handleClient(Socket client) {
        try {
            client.setTcpNoDelay(true);
            client.setSoTimeout(25000);
            BufferedInputStream in = new BufferedInputStream(client.getInputStream(), 8192);
            OutputStream out = client.getOutputStream();

            String requestLine = readLineCRLF(in);
            if (requestLine == null || requestLine.isEmpty()) return;
            String[] parts = requestLine.split(" ");
            if (parts.length < 3) return;
            String method = parts[0];
            String target = parts[1];
            String pathOnly = target.contains("?") ? target.substring(0, target.indexOf('?')) : target;

            Map<String, String> headers = new LinkedHashMap<>();
            String line;
            while ((line = readLineCRLF(in)) != null && !line.isEmpty()) {
                int colon = line.indexOf(':');
                if (colon > 0) {
                    headers.put(line.substring(0, colon).trim(), line.substring(colon + 1).trim());
                }
            }

            int contentLen = 0;
            for (Map.Entry<String, String> e : headers.entrySet()) {
                if ("content-length".equalsIgnoreCase(e.getKey())) {
                    try {
                        contentLen = Integer.parseInt(e.getValue());
                    } catch (NumberFormatException ignored) {
                    }
                }
            }
            byte[] reqBody = new byte[0];
            if (contentLen > 0 && contentLen <= 2 * 1024 * 1024) {
                reqBody = readExact(in, contentLen);
            }

            // Local router control endpoints
            if ("GET".equals(method) && "/_router/status".equals(pathOnly)) {
                sendJson(out, 200, getStatusJson().toString());
                return;
            }
            if ("POST".equals(method) && "/_router/mode".equals(pathOnly)) {
                try {
                    JSONObject bodyObj = new JSONObject(new String(reqBody, StandardCharsets.UTF_8));
                    String m = bodyObj.optString("mode", "auto");
                    if (!"auto".equals(m) && !"lan".equals(m) && !"aliyun".equals(m)) {
                        sendJson(out, 400, "{\"error\":\"Invalid mode\"}");
                        return;
                    }
                    synchronized (stateLock) {
                        this.mode = m;
                        recomputeActiveLocked();
                    }
                    sendJson(out, 200, probeNow().toString());
                } catch (Exception ex) {
                    sendJson(out, 400, "{\"error\":\"" + ex.getMessage() + "\"}");
                }
                return;
            }
            if ("POST".equals(method) && "/_router/probe".equals(pathOnly)) {
                sendJson(out, 200, probeNow().toString());
                return;
            }

            boolean isWebsocket = false;
            for (Map.Entry<String, String> e : headers.entrySet()) {
                if ("upgrade".equalsIgnoreCase(e.getKey()) && "websocket".equalsIgnoreCase(e.getValue())) {
                    isWebsocket = true;
                    break;
                }
            }
            boolean isStream = "/api/stream".equals(pathOnly);

            proxyRequest(client, in, out, method, target, headers, reqBody, isWebsocket, isStream);
        } catch (Throwable ignored) {
        } finally {
            try {
                client.close();
            } catch (IOException ignored) {
            }
        }
    }

    private void proxyRequest(
            Socket clientSock,
            BufferedInputStream clientIn,
            OutputStream clientOut,
            String method,
            String target,
            Map<String, String> headers,
            byte[] body,
            boolean isWebsocket,
            boolean isStream
    ) throws IOException {
        List<Upstream> candidates = candidateUpstreams();
        if (candidates.isEmpty()) {
            sendJson(clientOut, 503, "{\"error\":\"校园内网与阿里云转发均未就绪，正在重连...\"}");
            return;
        }

        String lastErr = "";
        for (Upstream up : candidates) {
            Socket upSock = null;
            try {
                upSock = new Socket();
                upSock.connect(new InetSocketAddress(up.host, up.port), "lan".equals(up.name) ? 2000 : 6000);
                upSock.setTcpNoDelay(true);
                upSock.setSoTimeout((isWebsocket || isStream) ? 0 : 22000);

                StringBuilder sb = new StringBuilder();
                sb.append(method).append(' ').append(target).append(" HTTP/1.1\r\n");
                sb.append("Host: ").append(up.host).append(':').append(up.port).append("\r\n");
                for (Map.Entry<String, String> e : headers.entrySet()) {
                    String kl = e.getKey().toLowerCase(Locale.ROOT);
                    if ("host".equals(kl) || "x-frd-token".equals(kl) || "x-honor8-router".equals(kl)) continue;
                    if (!isWebsocket && "connection".equals(kl)) continue;
                    sb.append(e.getKey()).append(": ").append(e.getValue()).append("\r\n");
                }
                sb.append("X-FRD-Token: ").append(token).append("\r\n");
                sb.append("X-Honor8-Router: 1\r\n");
                if (!isWebsocket) {
                    sb.append("Connection: close\r\n");
                }
                sb.append("\r\n");

                OutputStream upOut = upSock.getOutputStream();
                upOut.write(sb.toString().getBytes(StandardCharsets.UTF_8));
                if (body.length > 0) upOut.write(body);
                upOut.flush();

                BufferedInputStream upIn = new BufferedInputStream(upSock.getInputStream(), 8192);
                String statusLine = readLineCRLF(upIn);
                if (statusLine == null) throw new IOException("Upstream closed");

                List<String> respHeaders = new ArrayList<>();
                String hline;
                while ((hline = readLineCRLF(upIn)) != null && !hline.isEmpty()) {
                    String low = hline.toLowerCase(Locale.ROOT);
                    if (!isWebsocket && low.startsWith("connection:")) continue;
                    respHeaders.add(hline);
                }

                markRouteResult(up.name, true);

                StringBuilder outHead = new StringBuilder();
                outHead.append(statusLine).append("\r\n");
                for (String rh : respHeaders) {
                    outHead.append(rh).append("\r\n");
                }
                outHead.append("X-Honor8-Active-Route: ").append(up.name).append("\r\n");
                if (!isWebsocket) {
                    outHead.append("Connection: close\r\n");
                }
                outHead.append("\r\n");
                clientOut.write(outHead.toString().getBytes(StandardCharsets.UTF_8));
                clientOut.flush();

                if (isWebsocket && statusLine.contains(" 101 ")) {
                    clientSock.setSoTimeout(0);
                    final Socket fUp = upSock;
                    Thread c2u = new Thread(() -> pipeRaw(clientIn, upOut, fUp), "ws-c2u");
                    c2u.setDaemon(true);
                    c2u.start();
                    pipeRaw(upIn, clientOut, clientSock);
                    return;
                }

                // Stream response body (works for normal HTTP, downloads, AND unbuffered SSE!)
                byte[] buf = new byte[isStream ? 2048 : 16384];
                int r;
                while ((r = upIn.read(buf)) != -1) {
                    clientOut.write(buf, 0, r);
                    if (isStream) clientOut.flush();
                }
                clientOut.flush();
                return;
            } catch (IOException exc) {
                lastErr = "[" + up.name + "] " + exc.getMessage();
                markRouteResult(up.name, false);
                if ("aliyun".equals(up.name)) {
                    closeSshSession();
                }
            } finally {
                if (upSock != null) {
                    try {
                        upSock.close();
                    } catch (IOException ignored) {
                    }
                }
            }
        }
        sendJson(clientOut, 502, "{\"error\":\"双通道连接失败: " + lastErr.replace("\"", "'") + "\"}");
    }

    private static void pipeRaw(InputStream src, OutputStream dst, Socket closeOnEnd) {
        byte[] buf = new byte[8192];
        try {
            int n;
            while ((n = src.read(buf)) != -1) {
                dst.write(buf, 0, n);
                dst.flush();
            }
        } catch (IOException ignored) {
        } finally {
            try {
                closeOnEnd.close();
            } catch (IOException ignored) {
            }
        }
    }

    private static void sendJson(OutputStream out, int code, String json) throws IOException {
        byte[] payload = json.getBytes(StandardCharsets.UTF_8);
        String reason = (code == 200) ? "OK" : (code == 400 ? "Bad Request" : "Service Unavailable");
        String head = "HTTP/1.1 " + code + " " + reason + "\r\n"
                + "Content-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: " + payload.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "Connection: close\r\n\r\n";
        out.write(head.getBytes(StandardCharsets.US_ASCII));
        out.write(payload);
        out.flush();
    }

    private static String readLineCRLF(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream(128);
        int b;
        boolean sawCR = false;
        while ((b = in.read()) != -1) {
            if (b == '\n') {
                byte[] arr = baos.toByteArray();
                int len = (sawCR && arr.length > 0 && arr[arr.length - 1] == '\r') ? arr.length - 1 : arr.length;
                return new String(arr, 0, len, StandardCharsets.UTF_8);
            }
            sawCR = (b == '\r');
            baos.write(b);
            if (baos.size() > 16384) throw new IOException("Header line too long");
        }
        return baos.size() == 0 ? null : baos.toString(StandardCharsets.UTF_8.name());
    }

    private static byte[] readExact(InputStream in, int len) throws IOException {
        byte[] data = new byte[len];
        int off = 0;
        while (off < len) {
            int n = in.read(data, off, len - off);
            if (n < 0) break;
            off += n;
        }
        return data;
    }

    private static String readAssetText(Context ctx, String name) throws IOException {
        try (InputStream in = ctx.getAssets().open(name)) {
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1) baos.write(buf, 0, n);
            return baos.toString(StandardCharsets.UTF_8.name());
        }
    }

    private static boolean isPrivateIpv4(String ip) {
        if (ip == null || ip.isEmpty()) return false;
        String[] parts = ip.split("\\.");
        if (parts.length != 4) return false;
        try {
            int a = Integer.parseInt(parts[0]);
            int b = Integer.parseInt(parts[1]);
            int c = Integer.parseInt(parts[2]);
            int d = Integer.parseInt(parts[3]);
            if (a < 0 || a > 255 || b < 0 || b > 255 || c < 0 || c > 255 || d < 0 || d > 255) return false;
            return a == 10 || (a == 172 && b >= 16 && b <= 31) || (a == 192 && b == 168);
        } catch (NumberFormatException e) {
            return false;
        }
    }

    private static String hmacSha256Hex(String key, String data) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        return bytesToHex(mac.doFinal(data.getBytes(StandardCharsets.UTF_8)));
    }

    private static String bytesToHex(byte[] bytes) {
        char[] hex = "0123456789abcdef".toCharArray();
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int v = bytes[i] & 0xFF;
            out[i * 2] = hex[v >>> 4];
            out[i * 2 + 1] = hex[v & 0x0F];
        }
        return new String(out);
    }
}
