#!/usr/bin/env python3
"""Honor 8 Panel Smart Dual-Route Local Proxy (LAN Direct Priority + Aliyun SSH Relay).

Runs on macOS (127.0.0.1:8899) and transparently proxies HTTP + SSE traffic to the
Honor 8 dashboard, automatically preferring verified campus LAN direct access and
failing over to the Aliyun reverse SSH tunnel whenever LAN is unreachable.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

LISTEN_HOST = os.environ.get("HONOR8_PANEL_BIND", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("HONOR8_PANEL_PORT", "8899"))
PHONE_PANEL_PORT = int(os.environ.get("HONOR8_PHONE_PORT", "8899"))
ALIYUN_LOCAL_PORT = int(os.environ.get("HONOR8_ALIYUN_LOCAL_PORT", "18899"))
ALIYUN_REMOTE_PORT = int(os.environ.get("HONOR8_ALIYUN_REMOTE_PORT", "22899"))
ALIYUN_HOST_ALIAS = os.environ.get("HONOR8_RELAY_ALIAS", os.environ.get("HONOR8_ALIYUN_ALIAS", "relay"))
ALIYUN_PUBLIC_IP = os.environ.get("HONOR8_RELAY_HOST", os.environ.get("HONOR8_ALIYUN_IP", "relay.example.com"))

CONFIG_DIR = Path.home() / ".config/honor8-panel"
TOKEN_FILE = Path(os.environ.get("HONOR8_PANEL_TOKEN_FILE", str(CONFIG_DIR / "token")))
CACHE_FILE = CONFIG_DIR / "last_lan_ip.json"
LAN_RANGES = tuple(ipaddress.IPv4Network(c) for c in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "server", "date",
}


class RouteManager:
    def __init__(self, token: str) -> None:
        self.token = token
        self._lock = threading.Lock()
        self.mode = "auto"  # auto | lan | aliyun
        self.active_route = "offline"  # lan | aliyun | offline
        self.switch_count = 0

        self.lan_ip: str | None = self._load_cached_lan_ip()
        self.relay_updated_at: str | None = None
        self.lan_ok = False
        self.lan_rtt_ms: int | None = None
        self.lan_err: str | None = None

        self.aliyun_ok = False
        self.aliyun_rtt_ms: int | None = None
        self.aliyun_err: str | None = None
        self.last_probe_at: float = 0.0

        self._tunnel_proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._tunnel_thread = threading.Thread(target=self._tunnel_loop, daemon=True, name="aliyun-tunnel")
        self._probe_thread = threading.Thread(target=self._probe_loop, daemon=True, name="route-probe")

    def _load_cached_lan_ip(self) -> str | None:
        try:
            data = json.loads(CACHE_FILE.read_text())
            ip = str(ipaddress.IPv4Address(data["lan_ip"]))
            if any(ipaddress.IPv4Address(ip) in net for net in LAN_RANGES):
                return ip
        except Exception:
            pass
        return None

    def _save_cached_lan_ip(self, ip: str, updated_at: str | None) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CACHE_FILE.write_text(json.dumps({"lan_ip": ip, "updated_at": updated_at}) + "\n")
        except OSError:
            pass

    def start(self) -> None:
        self._tunnel_thread.start()
        # Run initial LAN discovery + probe immediately
        self.probe_now()
        self._probe_thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._tunnel_proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _tunnel_loop(self) -> None:
        """Keep a persistent local SSH forward to Aliyun's reverse panel port."""
        while not self._stop.is_set():
            cmd = [
                "/usr/bin/ssh", "-N", "-T",
                "-o", "BatchMode=yes",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ConnectTimeout=6",
                "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=2",
                "-L", f"127.0.0.1:{ALIYUN_LOCAL_PORT}:127.0.0.1:{ALIYUN_REMOTE_PORT}",
                ALIYUN_HOST_ALIAS,
            ]
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
                )
                self._tunnel_proc = proc
                while not self._stop.is_set() and proc.poll() is None:
                    time.sleep(0.5)
                if self._stop.is_set() and proc.poll() is None:
                    proc.terminate()
                    break
            except OSError:
                pass
            self._stop.wait(4.0)

    def _fetch_reported_lan_ip(self) -> tuple[str | None, str | None]:
        try:
            res = subprocess.run(
                [
                    "/usr/bin/ssh", "-T", "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=4",
                    ALIYUN_HOST_ALIAS, "cat", "/var/lib/frd-honor8-relay/status/current.json",
                ],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5.5, check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                obj = json.loads(res.stdout)
                ip = str(ipaddress.IPv4Address(obj["lan_ip"]))
                if any(ipaddress.IPv4Address(ip) in net for net in LAN_RANGES):
                    updated_at = obj.get("updated_at")
                    self._save_cached_lan_ip(ip, updated_at)
                    return ip, updated_at
        except Exception:
            pass
        return self.lan_ip, self.relay_updated_at

    def _verify_endpoint(self, host: str, port: int, timeout: float) -> tuple[bool, int | None, str | None]:
        nonce = secrets.token_hex(12)
        expected_sig = hmac.new(
            self.token.encode(), f"honor8-ping:{nonce}".encode(), hashlib.sha256
        ).hexdigest()
        t0 = time.monotonic()
        conn = None
        try:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.request("GET", f"/api/ping?nonce={nonce}")
            resp = conn.getresponse()
            raw = resp.read(4096)
            rtt = round((time.monotonic() - t0) * 1000)
            if resp.status != 200:
                return False, None, f"HTTP {resp.status}"
            data = json.loads(raw.decode("utf-8"))
            if data.get("ok") and hmac.compare_digest(str(data.get("sig", "")), expected_sig):
                return True, rtt, None
            return False, None, "HMAC 签名校验失败（目标非本机 Honor 8）"
        except Exception as exc:
            return False, None, str(exc)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def probe_now(self) -> dict:
        lan_ip, updated_at = self._fetch_reported_lan_ip()
        lan_ok, lan_rtt, lan_err = (False, None, "未获取内网 IP")
        if lan_ip:
            lan_ok, lan_rtt, lan_err = self._verify_endpoint(lan_ip, PHONE_PANEL_PORT, timeout=1.6)

        ali_ok, ali_rtt, ali_err = self._verify_endpoint("127.0.0.1", ALIYUN_LOCAL_PORT, timeout=3.5)

        with self._lock:
            if lan_ip:
                self.lan_ip = lan_ip
            if updated_at:
                self.relay_updated_at = updated_at
            self.lan_ok = lan_ok
            self.lan_rtt_ms = lan_rtt
            self.lan_err = lan_err
            self.aliyun_ok = ali_ok
            self.aliyun_rtt_ms = ali_rtt
            self.aliyun_err = ali_err
            self.last_probe_at = time.time()
            self._recompute_active_locked()
            return self.status_dict_locked()

    def _recompute_active_locked(self) -> None:
        prev = self.active_route
        if self.mode == "lan":
            nxt = "lan" if self.lan_ok else "offline"
        elif self.mode == "aliyun":
            nxt = "aliyun" if self.aliyun_ok else "offline"
        else:
            if self.lan_ok:
                nxt = "lan"
            elif self.aliyun_ok:
                nxt = "aliyun"
            else:
                nxt = "offline"
        if prev != "offline" and nxt != "offline" and prev != nxt:
            self.switch_count += 1
        self.active_route = nxt

    def _probe_loop(self) -> None:
        while not self._stop.wait(12.0):
            try:
                self.probe_now()
            except Exception:
                pass

    def set_mode(self, mode: str) -> dict:
        if mode not in ("auto", "lan", "aliyun"):
            raise ValueError("Invalid mode")
        with self._lock:
            self.mode = mode
            self._recompute_active_locked()
        return self.probe_now()

    def candidate_upstreams(self) -> list[tuple[str, str, int]]:
        with self._lock:
            lan = ("lan", self.lan_ip, PHONE_PANEL_PORT) if self.lan_ip else None
            ali = ("aliyun", "127.0.0.1", ALIYUN_LOCAL_PORT)
            if self.mode == "lan":
                return [lan] if lan else []
            if self.mode == "aliyun":
                return [ali]
            # auto: try active first, then other
            if self.active_route == "aliyun":
                return [ali] + ([lan] if lan else [])
            return ([lan] if lan else []) + [ali]

    def mark_route_result(self, route_name: str, ok: bool) -> None:
        with self._lock:
            if route_name == "lan":
                self.lan_ok = ok
            elif route_name == "aliyun":
                self.aliyun_ok = ok
            self._recompute_active_locked()

    def status_dict_locked(self) -> dict:
        return {
            "managed": True,
            "mode": self.mode,
            "active_route": self.active_route,
            "switch_count": self.switch_count,
            "relay_updated_at": self.relay_updated_at,
            "last_probe_at": round(self.last_probe_at, 1),
            "lan": {
                "ok": self.lan_ok,
                "ip": self.lan_ip,
                "port": PHONE_PANEL_PORT,
                "rtt_ms": self.lan_rtt_ms,
                "error": self.lan_err,
            },
            "aliyun": {
                "ok": self.aliyun_ok,
                "host": ALIYUN_PUBLIC_IP,
                "port": ALIYUN_REMOTE_PORT,
                "local_port": ALIYUN_LOCAL_PORT,
                "rtt_ms": self.aliyun_rtt_ms,
                "error": self.aliyun_err,
            },
        }

    def status_dict(self) -> dict:
        with self._lock:
            return self.status_dict_locked()


def make_proxy_handler(router: RouteManager):
    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            if os.environ.get("HONOR8_ROUTER_DEBUG") == "1":
                super().log_message(fmt, *args)

        def _send_json(self, code: int, data: dict) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            n = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(n) if n > 0 else b""

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/_router/status":
                self._send_json(200, router.status_dict())
                return
            if self.headers.get("Upgrade", "").lower() == "websocket":
                self._proxy_websocket()
                return
            self._proxy("GET", b"")

        def _proxy_websocket(self) -> None:
            candidates = router.candidate_upstreams()
            if not candidates:
                self._send_json(503, {"error": "内网直连与阿里云转发均未就绪"})
                return

            client_sock = self.connection
            last_err = ""
            for route_name, host, port in candidates:
                up_sock = None
                try:
                    up_sock = socket.create_connection((host, port), timeout=10.0)
                    up_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    lines = [f"GET {self.path} HTTP/1.1\r\n", f"Host: {host}:{port}\r\n"]
                    for k, v in self.headers.items():
                        kl = k.lower()
                        if kl in ("host", "x-frd-token", "x-honor8-router"):
                            continue
                        lines.append(f"{k}: {v}\r\n")
                    lines.append(f"X-FRD-Token: {router.token}\r\n")
                    lines.append("X-Honor8-Router: 1\r\n\r\n")
                    up_sock.sendall("".join(lines).encode("utf-8"))

                    # Read upstream handshake headers
                    resp_buf = bytearray()
                    while b"\r\n\r\n" not in resp_buf and len(resp_buf) < 16384:
                        chunk = up_sock.recv(4096)
                        if not chunk:
                            raise ConnectionError("Upstream closed during WS handshake")
                        resp_buf.extend(chunk)
                    sep = resp_buf.find(b"\r\n\r\n")
                    if sep < 0:
                        raise ConnectionError("Malformed WS handshake response")
                    head_bytes = bytes(resp_buf[:sep + 4])
                    extra_bytes = bytes(resp_buf[sep + 4:])

                    router.mark_route_result(route_name, True)
                    self.close_connection = True
                    client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    client_sock.sendall(head_bytes)
                    if extra_bytes:
                        client_sock.sendall(extra_bytes)

                    first_line = head_bytes.split(b"\r\n", 1)[0]
                    if b" 101 " not in first_line:
                        return

                    # Full-duplex raw WebSocket tunnel
                    up_sock.settimeout(None)
                    client_sock.settimeout(None)
                    sockets = [client_sock, up_sock]
                    while True:
                        readable, _, errored = select.select(sockets, [], sockets, 60.0)
                        if errored:
                            break
                        if not readable:
                            continue
                        for s in readable:
                            data = s.recv(8192)
                            if not data:
                                return
                            target = up_sock if s is client_sock else client_sock
                            target.sendall(data)
                    return
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    last_err = f"[{route_name}] {exc}"
                    router.mark_route_result(route_name, False)
                    continue
                finally:
                    if up_sock:
                        try:
                            up_sock.close()
                        except OSError:
                            pass
            self._send_json(502, {"error": f"WebSocket 双通道连接失败: {last_err}"})

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            body = self._read_body()
            if path == "/_router/mode":
                try:
                    data = json.loads(body.decode("utf-8") or "{}")
                    self._send_json(200, router.set_mode(str(data.get("mode", "auto"))))
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return
            if path == "/_router/probe":
                self._send_json(200, router.probe_now())
                return
            self._proxy("POST", body)

        def _proxy(self, method: str, body: bytes) -> None:
            is_stream = urlsplit(self.path).path == "/api/stream"
            candidates = router.candidate_upstreams()
            if not candidates:
                self._send_json(503, {"error": "内网直连与阿里云转发均未就绪，请检查网络连接"})
                return

            fwd_headers = {}
            for k, v in self.headers.items():
                if k.lower() not in HOP_BY_HOP:
                    fwd_headers[k] = v
            fwd_headers["X-FRD-Token"] = router.token
            fwd_headers["X-Honor8-Router"] = "1"
            if body:
                fwd_headers["Content-Length"] = str(len(body))

            last_err = ""
            for route_name, host, port in candidates:
                conn = None
                try:
                    timeout = 25.0 if is_stream else 20.0
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
                    conn.connect()
                    if conn.sock:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.request(method, self.path, body=body if method == "POST" else None, headers=fwd_headers)
                    resp = conn.getresponse()
                    router.mark_route_result(route_name, True)

                    ctype = resp.getheader("Content-Type", "")
                    is_sse = is_stream or "text/event-stream" in ctype

                    self.send_response(resp.status, resp.reason)
                    for hk, hv in resp.getheaders():
                        if hk.lower() in HOP_BY_HOP:
                            continue
                        if is_sse and hk.lower() == "content-length":
                            continue
                        self.send_header(hk, hv)
                    self.send_header("X-Honor8-Active-Route", route_name)
                    if is_sse:
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    self.end_headers()

                    if is_sse:
                        if self.connection:
                            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        while True:
                            chunk = resp.read1(4096)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    else:
                        payload = resp.read()
                        self.wfile.write(payload)
                        self.wfile.flush()
                    return
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    last_err = f"[{route_name}] {exc}"
                    router.mark_route_result(route_name, False)
                    continue
                finally:
                    if conn:
                        try:
                            conn.close()
                        except Exception:
                            pass

            self._send_json(502, {"error": f"Honor 8 面板双通道连接失败: {last_err}"})

    return ProxyHandler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    if not TOKEN_FILE.exists():
        print(f"Missing token file: {TOKEN_FILE}", file=sys.stderr)
        return 1
    token = TOKEN_FILE.read_text().strip()
    router = RouteManager(token)
    router.start()

    server = ReusableThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), make_proxy_handler(router))

    def handle_sig(*_) -> None:
        router.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    print(
        f"Honor 8 Smart Panel Router listening on http://{LISTEN_HOST}:{LISTEN_PORT} "
        f"(active={router.active_route}, lan={router.lan_ip})",
        flush=True,
    )
    try:
        server.serve_forever()
    finally:
        router.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
