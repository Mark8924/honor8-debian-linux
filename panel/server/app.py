#!/usr/bin/env python3
"""Honor 8 (FRD-AL00 / Debian 13) Real-Time Telemetry & Control Panel Backend.

Pure Python 3.13 standard library server providing:
- 1 Hz hardware telemetry collector (CPU 8-core, Mali-T880 GPU, Memory, Battery/Charger,
  12 thermal zones, cooling devices, Disk I/O, Network RX/TX, Display/LEDs)
- Server-Sent Events (SSE) live push stream + 5-minute ring history
- Multi-day UPower battery curve & kernel CHARGER_DISCONNECT/CONNECT outage analyzer
- Hardware controls (charge limit, display wake/sleep, backlight, RGB LED animator,
  camera torch, vibrator/find-phone, PipeWire audio, optional network keepalive trigger)
- Systemd service & timer manager + journal log viewer
- Live process radar, storage breakdown, safe file explorer, and quick shell runner
- Constant-time token/cookie authentication + HMAC-signed node verification ping
"""

from __future__ import annotations

import base64
import collections
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import hmac
from http import cookies as http_cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path
import pty
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

PROC = Path("/proc")
SYS = Path("/sys")
BATTERY = SYS / "class/power_supply/Battery"
CHARGER = SYS / "class/hw_power/charger/charge_data"
GPU = SYS / "class/devfreq/gpufreq"
BACKLIGHT = SYS / "class/backlight/lcd_backlight0"
PANEL_DPMS = SYS / "class/drm/card0-DSI-1/dpms"
LEDS = SYS / "class/leds"
VIBRATOR = SYS / "class/timed_output/vibrator/enable"
UPOWER_DIR = Path("/var/lib/upower")
CLAUDE_STATE = Path("/var/lib/claude-window/state.json")

BEIJING = ZoneInfo("Asia/Shanghai")
DEFAULT_PORT = int(os.environ.get("FRD_PANEL_PORT", "8899"))
DEFAULT_HOST = os.environ.get("FRD_PANEL_HOST", "0.0.0.0")
TOKEN_FILE = Path(os.environ.get("FRD_PANEL_TOKEN_FILE", "/etc/frd-panel/token"))
WEB_DIR = Path(os.environ.get("FRD_PANEL_WEB_DIR", str(Path(__file__).resolve().parent.parent / "web")))

CORE_SERVICES_META = {
    "frd-aliyun-relay.service": ("公网反向隧道与 IP 上报", "core"),
    "frd-campus-netkeeper.service": ("网络自动保活守护 (可选)", "core"),
    "frd-campus-netkeeper.timer": ("校园网心跳保活定时器", "timer"),
    "frd-charge-limit.service": ("电池充电上限保护 (70%/60%)", "core"),
    "frd-touch-boost.service": ("触控交互自动升频加速", "core"),
    "frd-power-key-display.service": ("电源键亮熄屏与黑屏自愈", "core"),
    "frd-native-standard15.service": ("原生 GNOME Wayland + Mali GPU 桌面", "core"),
    "frd-native-standard15-seat.service": ("GNOME 本地 PAM VT2 会话领航", "core"),
    "frd-desktop-audio.service": ("桌面扬声器与 PipeWire 音频", "core"),
    "frd-backlight.service": ("华为原厂背光适配服务", "core"),
    "frd-bluetooth-attach.service": ("BCM4345C0 蓝牙 UART 固件初始化", "core"),
    "frd-panel.service": ("Honor 8 实时监控与控制面板", "core"),
    "frd-zram.service": ("ZRAM 内存压缩交换 (4G LZ4)", "core"),
    "claude-window.service": ("Claude 窗口定时保活面板", "core"),
    "frd-root-console@ttyGS0.service": ("USB 调试根控制台 (ttyGS0)", "core"),
    "frd-root-console@ttyHwGS1.service": ("USB 辅助控制台 (ttyHwGS1)", "core"),
    "NetworkManager.service": ("网络管理器 (Wi-Fi / 路由)", "system"),
    "wpa_supplicant.service": ("Wi-Fi 认证守护进程", "system"),
    "ssh.service": ("OpenSSH 远程登录服务", "system"),
    "bluetooth.service": ("BlueZ 蓝牙协议栈", "system"),
    "upower.service": ("UPower 电源与电量历史记录", "system"),
    "systemd-timesyncd.service": ("NTP 网络自动对时", "system"),
    "systemd-journald.service": ("系统日志记录服务", "system"),
    "udisks2.service": ("存储磁盘挂载管理", "system"),
}

PROTECTED_NO_STOP = {
    "ssh.service",
    "frd-aliyun-relay.service",
    "frd-panel.service",
    "NetworkManager.service",
    "dbus.service",
    "systemd-journald.service",
    "systemd-udevd.service",
}

UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]{1,128}\.(service|timer|target)$")
SENSITIVE_PATHS = {
    "/etc/frd-panel/token",
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/frd-campus-netkeeper/credentials",
    "/var/lib/claude-window/panel-token",
}


def read_text(path: Path) -> str:
    try:
        return path.read_text(errors="ignore").strip()
    except OSError:
        return ""


def read_int(path: Path) -> int | None:
    raw = read_text(path)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def write_sysfs(path: Path, value: str) -> None:
    path.write_text(f"{value}\n")


def load_or_create_token() -> str:
    env_token = os.environ.get("FRD_PANEL_TOKEN", "").strip()
    if env_token:
        return env_token
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text().strip()
        if tok:
            return tok
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_hex(32)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(tok + "\n")
    return tok


def run_cmd(args: list[str], timeout: float = 5.0, user: str | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if user:
        pw = pwd.getpwnam(user)
        kwargs["user"] = pw.pw_uid
        kwargs["group"] = pw.pw_gid
        kwargs["extra_groups"] = []
    if env is not None:
        kwargs["env"] = env
    try:
        res = subprocess.run(args, **kwargs)
        return res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "Command timed out"
    except OSError as exc:
        return 127, "", str(exc)


class LedAnimator:
    """Thread-safe low-overhead controller for Honor 8 RGB notification LEDs.

    Note: Huawei's hisi_led_set driver emits kernel printk lines on every brightness write,
    so we deduplicate unchanged values, clear hardware triggers, keep battery mode static,
    and auto-stop flashy animations after 3 minutes to avoid eMMC journal wear & heat.
    """

    ANIM_AUTO_STOP_SEC = 180.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.mode = "off"
        self.color = [0, 210, 255]
        self._last_rgb: tuple[int | None, int | None, int | None] = (None, None, None)
        self._get_battery_pct = lambda: 68

    def bind_battery_fn(self, fn) -> None:
        self._get_battery_pct = fn

    def _clear_triggers(self) -> None:
        for name in ("red", "green", "blue"):
            t = LEDS / name / "trigger"
            if t.exists():
                try:
                    if "[none]" not in read_text(t):
                        write_sysfs(t, "none")
                except OSError:
                    pass

    def _set_rgb(self, r: int, g: int, b: int, force: bool = False) -> None:
        vals = (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        for idx, (name, val) in enumerate((("red", vals[0]), ("green", vals[1]), ("blue", vals[2]))):
            if not force and self._last_rgb[idx] == val:
                continue
            p = LEDS / name / "brightness"
            if p.exists():
                try:
                    write_sysfs(p, str(val))
                except OSError:
                    pass
        self._last_rgb = vals

    def _stop_worker_locked(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._stop_event.clear()

    def apply(self, mode: str, r: int = 0, g: int = 210, b: int = 255) -> dict:
        mode = mode.lower().strip()
        if mode not in ("off", "solid", "breathe", "rainbow", "police", "battery"):
            raise ValueError(f"Unsupported LED mode: {mode}")
        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))

        with self._lock:
            self._stop_worker_locked()
            self._clear_triggers()
            self.mode = mode
            self.color = [r, g, b]
            if mode == "off":
                self._set_rgb(0, 0, 0, force=True)
            elif mode == "solid":
                self._set_rgb(r, g, b, force=True)
            else:
                self._thread = threading.Thread(
                    target=self._run_loop, args=(mode, r, g, b), daemon=True, name="led-anim"
                )
                self._thread.start()
        return self.status()

    def _run_loop(self, mode: str, r: int, g: int, b: int) -> None:
        step = 0
        started = time.monotonic()
        while not self._stop_event.is_set():
            if mode == "battery":
                pct = self._get_battery_pct()
                if pct >= 60:
                    cr, cg, cb = 0, 180, 60
                elif pct >= 25:
                    cr, cg, cb = 220, 130, 0
                else:
                    cr, cg, cb = 240, 20, 20
                self._set_rgb(cr, cg, cb)
                self._stop_event.wait(60.0)
                continue

            if time.monotonic() - started >= self.ANIM_AUTO_STOP_SEC:
                # Auto-stop flashy animation after 3 min to keep thermals & eMMC log clean
                self._set_rgb(0, 0, 0)
                self.mode = "off"
                return

            if mode == "breathe":
                phase = (math.sin(step * 0.45) + 1.0) * 0.5
                brightness = 0.08 + 0.92 * (phase ** 1.8)
                self._set_rgb(int(r * brightness), int(g * brightness), int(b * brightness))
                self._stop_event.wait(0.28)
            elif mode == "rainbow":
                hue = (step * 18) % 360
                rr, gg, bb = hsv_to_rgb(hue / 360.0, 1.0, 0.85)
                self._set_rgb(rr, gg, bb)
                self._stop_event.wait(0.30)
            elif mode == "police":
                seq = (
                    (255, 0, 0), (0, 0, 0), (255, 0, 0), (0, 0, 0),
                    (0, 40, 255), (0, 0, 0), (0, 40, 255), (0, 0, 0),
                )
                self._set_rgb(*seq[step % len(seq)])
                self._stop_event.wait(0.22)
            step += 1

    def status(self) -> dict:
        return {
            "mode": self.mode,
            "color": list(self.color),
            "red": read_int(LEDS / "red/brightness") or 0,
            "green": read_int(LEDS / "green/brightness") or 0,
            "blue": read_int(LEDS / "blue/brightness") or 0,
        }


def hsv_to_rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    i = int(h * 6.0)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i = i % 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return int(r * 255), int(g * 255), int(b * 255)


class TelemetryCollector:
    """1 Hz non-blocking hardware telemetry sampler with SSE fan-out."""

    def __init__(self, led_animator: LedAnimator) -> None:
        self.led_animator = led_animator
        self._lock = threading.Lock()
        self.history: collections.deque[dict] = collections.deque(maxlen=300)
        self.latest: dict | None = None
        self._subscribers: dict[int, tuple[collections.deque, threading.Condition]] = {}

        self._prev_cpu: dict[str, tuple[int, int, int, int, int]] = {}
        self._prev_disk: dict[str, tuple[int, int]] = {}
        self._prev_net: dict[str, tuple[int, int]] = {}
        self._prev_ts: float = 0.0

        self._slow_cache: dict = {}
        self._slow_ts: float = 0.0
        self._last_activity: float = 0.0
        self._wake_event = threading.Event()
        self._prev_ext_power: bool | None = None
        self._power_history_cache: dict[int, tuple[float, dict]] = {}
        self._charger_events_file = Path("/var/lib/frd-panel/charger-events.json")
        self._charger_events: list[tuple[float, str]] = []
        self._charger_scanned_until: float = 0.0
        self._charger_scan_done = threading.Event()
        self._load_charger_events()
        self._proc_prev: dict[int, tuple[int, float]] = {}

        self.static_info = self._read_static_info()
        self.led_animator.bind_battery_fn(self.current_battery_pct)

        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="telemetry-1hz")
        self._slow_thread = threading.Thread(target=self._slow_loop, daemon=True, name="telemetry-slow")
        self._outage_thread = threading.Thread(target=self._outage_boot_backfill, daemon=True, name="outage-backfill")

    def mark_active(self) -> None:
        now = time.monotonic()
        was_idle = not self.is_active()
        self._last_activity = now
        if was_idle:
            self._wake_event.set()

    def is_active(self) -> bool:
        with self._lock:
            has_subs = bool(self._subscribers)
        return has_subs or (time.monotonic() - self._last_activity) < 35.0

    def start(self) -> None:
        self._refresh_slow()
        self._sample_once()
        self._thread.start()
        self._slow_thread.start()
        if not self._charger_scan_done.is_set():
            self._outage_thread.start()

    def _save_charger_events_locked(self, now: float) -> None:
        try:
            self._charger_events_file.parent.mkdir(parents=True, exist_ok=True)
            self._charger_events_file.write_text(json.dumps({
                "scanned_until": now,
                "events": [[round(t, 3), k] for t, k in self._charger_events],
            }) + "\n")
        except OSError:
            pass

    def _record_live_power_edge(self, now: float, ext_power: bool) -> None:
        prev = self._prev_ext_power
        self._prev_ext_power = ext_power
        if prev is None or prev == ext_power:
            return
        kind = "connect" if ext_power else "disconnect"
        with self._lock:
            self._charger_events.append((now, kind))
            cutoff_keep = now - 30 * 86400
            self._charger_events = [e for e in self._charger_events if e[0] >= cutoff_keep]
            self._charger_scanned_until = now
            self._power_history_cache.clear()
            self._save_charger_events_locked(now)

    def _load_charger_events(self) -> None:
        try:
            if self._charger_events_file.exists():
                data = json.loads(self._charger_events_file.read_text())
                self._charger_events = [(float(e[0]), str(e[1])) for e in data.get("events", [])]
                self._charger_scanned_until = float(data.get("scanned_until", 0.0))
                if self._charger_scanned_until > 0:
                    self._charger_scan_done.set()
        except Exception:
            pass

    def _scan_charger_events(self) -> None:
        now = time.time()
        since_ts = now - 7 * 86400
        since_str = datetime.fromtimestamp(since_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        rc, out, _ = run_cmd(
            [
                "/usr/bin/journalctl", "-k", "--since", since_str, "--no-pager",
                "-o", "short-unix", "--grep", r"\[handle_event\] type: CHARGER_(DIS)?CONNECT",
            ],
            timeout=25.0,
        )
        if rc != 0:
            self._charger_scan_done.set()
            return
        merged: dict[tuple[int, str], tuple[float, str]] = {
            (int(round(ts)), kind): (ts, kind) for ts, kind in self._charger_events
        }
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            try:
                ets = float(parts[0])
            except ValueError:
                continue
            if "CHARGER_DISCONNECT" in line:
                merged[(int(round(ets)), "disconnect")] = (ets, "disconnect")
            elif "CHARGER_CONNECT" in line:
                merged[(int(round(ets)), "connect")] = (ets, "connect")
        cutoff_keep = now - 30 * 86400
        ordered = sorted((v for v in merged.values() if v[0] >= cutoff_keep), key=lambda x: x[0])
        with self._lock:
            self._charger_events = ordered
            self._charger_scanned_until = now
            self._power_history_cache.clear()
            self._save_charger_events_locked(now)
        self._charger_scan_done.set()

    def _outage_boot_backfill(self) -> None:
        """One-time journal backfill only when charger-events.json does not exist yet."""
        try:
            self._scan_charger_events()
        except Exception:
            self._charger_scan_done.set()

    def stop(self) -> None:
        self._stop.set()

    def current_battery_pct(self) -> int:
        snap = self.latest
        if snap and snap.get("battery", {}).get("capacity") is not None:
            return int(snap["battery"]["capacity"])
        return read_int(BATTERY / "capacity") or 50

    def _read_static_info(self) -> dict:
        os_rel = {}
        for line in read_text(Path("/etc/os-release")).splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                os_rel[k] = v.strip('"')
        uname = os.uname()
        cpu_count = os.cpu_count() or 8
        drm_modes = read_text(SYS / "class/drm/card0-DSI-1/modes").splitlines()
        return {
            "device": "Huawei Honor 8 (FRD-AL00)",
            "soc": "HiSilicon Kirin 950 (4×A72 + 4×A53)",
            "gpu_name": "ARM Mali-T880 MP4 (Panfrost)",
            "hostname": uname.nodename,
            "kernel": f"{uname.release} {uname.version.split()[0] if uname.version else ''}".strip(),
            "kernel_full": uname.release,
            "arch": uname.machine,
            "os": os_rel.get("PRETTY_NAME", "Debian GNU/Linux 13 (trixie)"),
            "cpu_count": cpu_count,
            "display_resolution": drm_modes[0] if drm_modes else "1080x1920",
        }

    def _read_cpu_raw(self) -> dict[str, tuple[int, int, int, int, int]]:
        out = {}
        for line in read_text(PROC / "stat").splitlines():
            if not line.startswith("cpu"):
                continue
            parts = line.split()
            name = parts[0]
            nums = [int(x) for x in parts[1:9]]
            while len(nums) < 8:
                nums.append(0)
            total = sum(nums)
            idle = nums[3] + nums[4]
            user = nums[0] + nums[1]
            sys_t = nums[2] + nums[5] + nums[6]
            iowait = nums[4]
            out[name] = (total, idle, user, sys_t, iowait)
        return out

    def _read_disk_raw(self) -> dict[str, tuple[int, int]]:
        out = {}
        for dev in ("mmcblk0", "mmcblk1"):
            stat_path = SYS / "block" / dev / "stat"
            fields = read_text(stat_path).split()
            if len(fields) >= 7:
                out[dev] = (int(fields[2]) * 512, int(fields[6]) * 512)
        return out

    def _read_net_raw(self) -> dict[str, tuple[int, int]]:
        out = {}
        net_dir = SYS / "class/net"
        if net_dir.exists():
            for iface in net_dir.iterdir():
                name = iface.name
                if name in ("lo", "sit0") or name.startswith("p2p"):
                    continue
                rx = read_int(iface / "statistics/rx_bytes")
                tx = read_int(iface / "statistics/tx_bytes")
                if rx is not None and tx is not None:
                    out[name] = (rx, tx)
        return out

    def _get_ipv4_map(self) -> dict[str, str]:
        rc, out, _ = run_cmd(["/usr/sbin/ip", "-4", "-j", "addr", "show"], timeout=2.0)
        result = {}
        if rc == 0 and out.strip():
            try:
                for item in json.loads(out):
                    ifname = item.get("ifname", "")
                    for addr in item.get("addr_info", []):
                        if addr.get("family") == "inet":
                            result[ifname] = addr.get("local", "")
                            break
            except (ValueError, KeyError):
                pass
        return result

    def _refresh_slow(self) -> None:
        # Quick core services status (checked first so headless mode skips wpctl/busctl forks)
        core_units = [
            "frd-aliyun-relay.service",
            "frd-campus-netkeeper.timer",
            "frd-charge-limit.service",
            "frd-zram.service",
            "frd-touch-boost.service",
            "frd-power-key-display.service",
            "frd-native-standard15.service",
            "frd-desktop-audio.service",
            "claude-window.service",
            "bluetooth.service",
            "ssh.service",
        ]
        probe_units = [*core_units, "frd-native-desktop.target"]
        rc, out, _ = run_cmd(["/usr/bin/systemctl", "is-active", *probe_units], timeout=2.5)
        states = out.splitlines()
        core_health = {}
        for idx, unit in enumerate(core_units):
            core_health[unit] = states[idx].strip() if idx < len(states) else "unknown"
        target_state = states[len(core_units)].strip() if len(states) > len(core_units) else "unknown"
        desktop_svc_state = core_health.get("frd-native-standard15.service", "unknown")
        if target_state == "active" and desktop_svc_state == "active":
            desktop_state = "active"
        elif target_state == "activating" or desktop_svc_state == "activating":
            desktop_state = "activating"
        elif target_state == "deactivating" or desktop_svc_state == "deactivating":
            desktop_state = "deactivating"
        else:
            desktop_state = "inactive"
        desktop_info = {"running": desktop_state == "active", "state": desktop_state}

        # Wi-Fi details
        wifi = {"ssid": None, "freq_mhz": None, "signal_dbm": None, "tx_bitrate": None, "connected": False}
        rc, out, _ = run_cmd(["/usr/sbin/iw", "dev", "wlan0", "link"], timeout=2.5)
        if rc == 0 and "Connected to" in out:
            wifi["connected"] = True
            for line in out.splitlines():
                s = line.strip()
                if s.startswith("SSID:"):
                    wifi["ssid"] = s.split(":", 1)[1].strip()
                elif s.startswith("freq:"):
                    try:
                        wifi["freq_mhz"] = float(s.split(":", 1)[1].strip())
                    except ValueError:
                        pass
                elif s.startswith("signal:"):
                    m = re.search(r"(-?\d+)", s)
                    if m:
                        wifi["signal_dbm"] = int(m.group(1))
                elif s.startswith("tx bitrate:"):
                    wifi["tx_bitrate"] = s.split(":", 1)[1].strip()

        ips = self._get_ipv4_map()

        # Audio volume via PipeWire as frd (only when desktop audio daemon is active)
        audio = {"volume": None, "muted": False, "available": False}
        if core_health.get("frd-desktop-audio.service") == "active":
            rc, out, _ = run_cmd(
                ["/usr/bin/wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
                timeout=2.5,
                user="frd",
                env={"XDG_RUNTIME_DIR": "/run/user/1000", "PATH": "/usr/bin:/bin"},
            )
            if rc == 0 and "Volume:" in out:
                m = re.search(r"Volume:\s*([0-9.]+)", out)
                if m:
                    audio["volume"] = round(float(m.group(1)) * 100)
                    audio["muted"] = "[MUTED]" in out
                    audio["available"] = True

        # Bluetooth status
        bt = {"powered": False, "name": "frd-linux", "connected_devices": []}
        rc, out, _ = run_cmd(["/usr/bin/bluetoothctl", "show"], timeout=2.5)
        if rc == 0:
            for line in out.splitlines():
                s = line.strip()
                if s.startswith("Powered:"):
                    bt["powered"] = "yes" in s.lower()
                elif s.startswith("Alias:"):
                    bt["name"] = s.split(":", 1)[1].strip()
        rc, out, _ = run_cmd(["/usr/bin/bluetoothctl", "devices", "Connected"], timeout=2.5)
        if rc == 0 and out.strip():
            for line in out.splitlines():
                parts = line.strip().split(None, 2)
                if len(parts) >= 3 and parts[0] == "Device":
                    bt["connected_devices"].append({"mac": parts[1], "name": parts[2]})

        # Storage partitions
        mounts_spec = [
            ("/", "系统根目录 (eMMC)", "mmcblk0p61"),
            ("/home", "用户与扩展存储 (microSD)", "mmcblk1p1"),
            ("/system-full", "Android 系统镜像", "mmcblk0p54"),
            ("/vendor", "Android Vendor 固件", "mmcblk0p57"),
            ("/tmp", "内存临时盘 (tmpfs)", "tmpfs"),
        ]
        storage = []
        for mnt, label, dev in mounts_spec:
            if not os.path.ismount(mnt) and mnt != "/":
                continue
            try:
                st = os.statvfs(mnt)
                total = st.f_blocks * st.f_frsize
                avail = st.f_bavail * st.f_frsize
                used = (st.f_blocks - st.f_bfree) * st.f_frsize
                pct = round(100.0 * used / (used + avail), 1) if (used + avail) > 0 else 0.0
                storage.append({
                    "mount": mnt,
                    "label": label,
                    "device": dev,
                    "total_gb": round(total / (1024 ** 3), 2),
                    "used_gb": round(used / (1024 ** 3), 2),
                    "avail_gb": round(avail / (1024 ** 3), 2),
                    "percent": pct,
                })
            except OSError:
                pass

        # Netkeeper last message
        nk = {"status": "unknown", "last_check": None}
        rc, out, _ = run_cmd(
            ["/usr/bin/journalctl", "-u", "frd-campus-netkeeper.service", "-n", "6", "--no-pager", "-o", "short-unix"],
            timeout=2.5,
        )
        if rc == 0:
            for line in reversed(out.splitlines()):
                if "ONLINE" in line or "LOGIN" in line or "FAIL" in line or "ERROR" in line:
                    parts = line.split(None, 4)
                    try:
                        nk["last_check"] = float(parts[0])
                    except (ValueError, IndexError):
                        pass
                    nk["status"] = "ONLINE" if "ONLINE" in line else line[-80:]
                    break

        # Claude window summary
        cw = {"running": core_health.get("claude-window.service") == "active", "enabled": False, "model": None, "next": None, "auth": None, "last_log": None}
        if CLAUDE_STATE.exists():
            try:
                data = json.loads(CLAUDE_STATE.read_text())
                cw["enabled"] = bool(data.get("enabled"))
                cw["model"] = data.get("model")
                cw["next"] = data.get("next")
                cw["auth"] = data.get("auth")
                logs = data.get("logs") or []
                if logs:
                    cw["last_log"] = logs[-1]
            except (OSError, ValueError):
                pass

        # Mutter display power save mode (only query when GNOME desktop is running)
        mutter_mode = None
        if desktop_svc_state == "active":
            rc, out, _ = run_cmd(
                [
                    "/usr/bin/busctl", "--address=unix:path=/run/user/1000/bus", "--timeout=2",
                    "get-property", "org.gnome.Mutter.DisplayConfig",
                    "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig", "PowerSaveMode",
                ],
                timeout=3.0,
                user="frd",
            )
            if rc == 0 and out.strip().startswith("i "):
                try:
                    mutter_mode = int(out.strip().split()[1])
                except ValueError:
                    pass

        with self._lock:
            self._slow_cache = {
                "wifi": wifi,
                "ips": ips,
                "audio": audio,
                "bluetooth": bt,
                "storage": storage,
                "core_health": core_health,
                "desktop": desktop_info,
                "netkeeper": nk,
                "claude_window": cw,
                "mutter_power_save": mutter_mode,
            }
            self._slow_ts = time.time()

    def _slow_loop(self) -> None:
        while not self._stop.is_set():
            if self.is_active():
                if time.time() - self._slow_ts >= 10.0:
                    try:
                        self._refresh_slow()
                    except Exception:
                        pass
                self._stop.wait(2.0)
            else:
                # Zero subprocesses spawned while nobody has the dashboard open!
                self._wake_event.wait(timeout=30.0)
                self._wake_event.clear()

    def _sample_once(self) -> dict:
        now = time.time()
        mono = time.monotonic()
        dt = (mono - self._prev_ts) if self._prev_ts > 0 else 1.0
        dt = max(0.2, dt)

        # CPU
        cpu_now = self._read_cpu_raw()
        cpu_total_pct = 0.0
        cpu_user_pct = 0.0
        cpu_sys_pct = 0.0
        cpu_iowait_pct = 0.0
        per_core = []
        if self._prev_cpu:
            if "cpu" in cpu_now and "cpu" in self._prev_cpu:
                t1, i1, u1, s1, w1 = cpu_now["cpu"]
                t0, i0, u0, s0, w0 = self._prev_cpu["cpu"]
                d_tot = max(1, t1 - t0)
                d_idle = max(0, min(d_tot, i1 - i0))
                cpu_total_pct = round(100.0 * (d_tot - d_idle) / d_tot, 1)
                cpu_user_pct = round(100.0 * max(0, u1 - u0) / d_tot, 1)
                cpu_sys_pct = round(100.0 * max(0, s1 - s0) / d_tot, 1)
                cpu_iowait_pct = round(100.0 * max(0, w1 - w0) / d_tot, 1)
            for idx in range(8):
                key = f"cpu{idx}"
                if key in cpu_now and key in self._prev_cpu:
                    t1, i1, *_ = cpu_now[key]
                    t0, i0, *_ = self._prev_cpu[key]
                    d_tot = max(1, t1 - t0)
                    d_idle = max(0, min(d_tot, i1 - i0))
                    per_core.append(round(100.0 * (d_tot - d_idle) / d_tot, 1))
                else:
                    per_core.append(0.0)
        else:
            per_core = [0.0] * 8
        self._prev_cpu = cpu_now

        # CPU clusters
        clusters = []
        for pol in ("policy0", "policy4"):
            p = SYS / "devices/system/cpu/cpufreq" / pol
            if p.exists():
                clusters.append({
                    "id": pol,
                    "label": "小核 A53 (0-3)" if pol == "policy0" else "大核 A72 (4-7)",
                    "cur_mhz": round((read_int(p / "scaling_cur_freq") or 0) / 1000),
                    "min_mhz": round((read_int(p / "scaling_min_freq") or 0) / 1000),
                    "max_mhz": round((read_int(p / "scaling_max_freq") or 0) / 1000),
                    "governor": read_text(p / "scaling_governor"),
                })

        # GPU Mali-T880
        gpu_util = read_int(GPU / "mali_ondemand/utilisation") or 0
        gpu_cur_hz = read_int(GPU / "cur_freq") or 0
        gpu_avail = [int(x) // 1_000_000 for x in read_text(GPU / "available_frequencies").split() if x.isdigit()]
        gpu_info = {
            "util_pct": gpu_util,
            "cur_mhz": round(gpu_cur_hz / 1_000_000),
            "max_mhz": max(gpu_avail) if gpu_avail else 900,
            "min_mhz": min(gpu_avail) if gpu_avail else 120,
            "governor": read_text(GPU / "governor"),
            "available_mhz": gpu_avail,
        }

        # Memory
        mem_raw = {}
        for line in read_text(PROC / "meminfo").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                mem_raw[parts[0].rstrip(":")] = int(parts[1])
        m_tot = mem_raw.get("MemTotal", 1)
        m_avail = mem_raw.get("MemAvailable", 0)
        m_used = max(0, m_tot - m_avail)
        s_tot = mem_raw.get("SwapTotal", 0)
        s_free = mem_raw.get("SwapFree", 0)
        s_used = max(0, s_tot - s_free)

        # Live ZRAM compression stats (/sys/block/zram0)
        zram_info = {"active": False}
        zram_dir = SYS / "block/zram0"
        if zram_dir.exists():
            z_disk = read_int(zram_dir / "disksize") or 0
            if z_disk > 0:
                algo_raw = read_text(zram_dir / "comp_algorithm")
                m_algo = re.search(r"\[([^\]]+)\]", algo_raw)
                algo = m_algo.group(1) if m_algo else algo_raw.split()[0] if algo_raw else "zram"
                streams = read_int(zram_dir / "max_comp_streams") or 1
                mm_fields = [int(x) for x in read_text(zram_dir / "mm_stat").split() if x.isdigit()]
                orig_b = mm_fields[0] if len(mm_fields) > 0 else 0
                compr_b = mm_fields[1] if len(mm_fields) > 1 else 0
                mem_used_b = mm_fields[2] if len(mm_fields) > 2 else 0
                mem_lim_b = mm_fields[3] if len(mm_fields) > 3 else (read_int(zram_dir / "mem_limit") or 0)
                mem_peak_b = mm_fields[4] if len(mm_fields) > 4 else 0
                same_pages = mm_fields[5] if len(mm_fields) > 5 else 0
                ratio = round(orig_b / compr_b, 2) if (orig_b >= 262144 and compr_b > 0) else None
                zram_info = {
                    "active": s_tot > 0,
                    "algo": algo.upper(),
                    "streams": streams,
                    "disksize_mb": round(z_disk / (1024 ** 2), 1),
                    "mem_limit_mb": round(mem_lim_b / (1024 ** 2), 1),
                    "orig_mb": round(orig_b / (1024 ** 2), 2),
                    "compr_mb": round(compr_b / (1024 ** 2), 2),
                    "mem_used_mb": round(mem_used_b / (1024 ** 2), 2),
                    "mem_peak_mb": round(mem_peak_b / (1024 ** 2), 2),
                    "same_pages": same_pages,
                    "ratio": ratio,
                }

        mem_info = {
            "total_mb": round(m_tot / 1024, 1),
            "used_mb": round(m_used / 1024, 1),
            "avail_mb": round(m_avail / 1024, 1),
            "buffers_mb": round(mem_raw.get("Buffers", 0) / 1024, 1),
            "cached_mb": round(mem_raw.get("Cached", 0) / 1024, 1),
            "percent": round(100.0 * m_used / m_tot, 1) if m_tot else 0.0,
            "swap_total_mb": round(s_tot / 1024, 1),
            "swap_used_mb": round(s_used / 1024, 1),
            "swap_percent": round(100.0 * s_used / s_tot, 1) if s_tot else 0.0,
            "zram": zram_info,
        }

        # Battery & Charger
        cap = read_int(BATTERY / "capacity")
        volt_uv = read_int(BATTERY / "voltage_now")
        curr_ua = read_int(BATTERY / "current_now")
        btemp = read_int(BATTERY / "temp")
        c_full = read_int(BATTERY / "charge_full")
        c_design = read_int(BATTERY / "charge_full_design")
        mains_on = read_int(SYS / "class/power_supply/Mains/online") == 1
        usb_on = read_int(SYS / "class/power_supply/USB/online") == 1
        self._record_live_power_edge(now, mains_on or usb_on)
        vbus_mv = read_int(CHARGER / "Vbus")
        ibus_ma = read_int(CHARGER / "Ibus")
        vsys_uv = read_int(CHARGER / "voltage_sys")
        limit_pct = read_int(CHARGER / "charge_control_end_threshold")
        hyst_pct = read_int(CHARGER / "charge_control_hysteresis")
        chg_type = read_int(CHARGER / "chargerType")
        chg_type_map = {0: "USB", 1: "BC_USB", 2: "Non-Std", 3: "DCP 充电器", 4: "None", 5: "FCP 快充", 6: "PD"}
        input_w = round((vbus_mv * ibus_ma) / 1_000_000.0, 2) if (vbus_mv is not None and ibus_ma is not None and vbus_mv > 0) else 0.0
        batt_w = round((volt_uv * curr_ua) / 1e12, 2) if (volt_uv is not None and curr_ua is not None) else 0.0
        health_pct = round(100.0 * c_full / c_design, 1) if (c_full and c_design) else None

        battery_info = {
            "capacity": cap,
            "status": read_text(BATTERY / "status") or "Unknown",
            "health": read_text(BATTERY / "health") or "Good",
            "voltage_v": round(volt_uv / 1_000_000.0, 3) if volt_uv is not None else None,
            "current_ma": round(curr_ua / 1000.0, 1) if curr_ua is not None else None,
            "temp_c": round(btemp / 10.0, 1) if btemp is not None else None,
            "charge_full_mah": round(c_full / 1000.0) if c_full else None,
            "charge_design_mah": round(c_design / 1000.0) if c_design else None,
            "health_pct": health_pct,
            "mains_online": mains_on,
            "usb_online": usb_on,
            "external_power": mains_on or usb_on,
            "vbus_mv": vbus_mv,
            "ibus_ma": ibus_ma,
            "input_watts": input_w,
            "battery_watts": batt_w,
            "voltage_sys_v": round(vsys_uv / 1_000_000.0, 3) if vsys_uv is not None else None,
            "charger_type": chg_type_map.get(chg_type, f"Type {chg_type}") if chg_type is not None else "Unknown",
            "charge_limit": limit_pct if limit_pct is not None else 0,
            "charge_hysteresis": hyst_pct if hyst_pct is not None else 10,
            "enable_charger": read_int(CHARGER / "enable_charger") == 1,
        }

        # Thermal zones & cooling
        thermal_labels = {
            "soc_thermal": "SoC 核心",
            "cluster0": "小核 A53",
            "cluster1": "大核 A72",
            "gpu": "Mali GPU",
            "Battery": "电池本体",
            "charger": "充电芯片",
            "system_h": "主板热区",
            "modem": "基带芯片",
            "pa_0": "射频功放",
            "dcxo0": "晶振温补",
            "flash_led": "闪光灯区",
            "shell": "机身外壳",
        }
        thermals = []
        for z in sorted((SYS / "class/thermal").glob("thermal_zone*"), key=lambda p: int(p.name.removeprefix("thermal_zone"))):
            t_name = read_text(z / "type")
            t_val = read_int(z / "temp")
            if not t_name or t_val is None:
                continue
            c_val = round(t_val / 1000.0, 1) if abs(t_val) > 200 else round(t_val / 1.0, 1)
            thermals.append({
                "id": t_name,
                "label": thermal_labels.get(t_name, t_name),
                "temp_c": c_val,
            })

        cooling = []
        cooling_labels = {
            "thermal-devfreq-0": "GPU 温控降频",
            "thermal-cpufreq-0": "小核温控降频",
            "thermal-cpufreq-1": "大核温控降频",
        }
        for c in sorted((SYS / "class/thermal").glob("cooling_device*")):
            ctype = read_text(c / "type")
            cur = read_int(c / "cur_state") or 0
            mx = read_int(c / "max_state") or 1
            cooling.append({
                "id": c.name,
                "type": ctype,
                "label": cooling_labels.get(ctype, ctype),
                "cur": cur,
                "max": mx,
            })

        # Disk I/O rates
        disk_now = self._read_disk_raw()
        disk_io = {}
        total_r_bps = 0.0
        total_w_bps = 0.0
        for dev, (rb, wb) in disk_now.items():
            if dev in self._prev_disk:
                prb, pwb = self._prev_disk[dev]
                r_rate = max(0.0, (rb - prb) / dt)
                w_rate = max(0.0, (wb - pwb) / dt)
            else:
                r_rate, w_rate = 0.0, 0.0
            total_r_bps += r_rate
            total_w_bps += w_rate
            disk_io[dev] = {"read_bps": round(r_rate, 1), "write_bps": round(w_rate, 1)}
        self._prev_disk = disk_now

        # Network rates
        net_now = self._read_net_raw()
        net_ifaces = {}
        primary_rx_bps = 0.0
        primary_tx_bps = 0.0
        for name, (rx, tx) in net_now.items():
            if name in self._prev_net:
                prx, ptx = self._prev_net[name]
                rx_rate = max(0.0, (rx - prx) / dt)
                tx_rate = max(0.0, (tx - ptx) / dt)
            else:
                rx_rate, tx_rate = 0.0, 0.0
            net_ifaces[name] = {
                "rx_bps": round(rx_rate, 1),
                "tx_bps": round(tx_rate, 1),
                "rx_total_mb": round(rx / (1024 ** 2), 1),
                "tx_total_mb": round(tx / (1024 ** 2), 1),
                "operstate": read_text(SYS / "class/net" / name / "operstate"),
            }
            if name == "wlan0":
                primary_rx_bps = rx_rate
                primary_tx_bps = tx_rate
        self._prev_net = net_now
        self._prev_ts = mono

        # Display & LEDs & Torch
        bl_cur = read_int(BACKLIGHT / "brightness") or 0
        bl_act = read_int(BACKLIGHT / "actual_brightness") or 0
        bl_max = read_int(BACKLIGHT / "max_brightness") or 9960
        dpms = read_text(PANEL_DPMS) or "Unknown"
        torch_lvl = read_int(LEDS / "torch/brightness") or 0
        torch_max = read_int(LEDS / "torch/max_brightness") or 9

        # Uptime & loadavg
        uptime_parts = read_text(PROC / "uptime").split()
        uptime_sec = float(uptime_parts[0]) if uptime_parts else 0.0
        load1, load5, load15 = os.getloadavg()

        with self._lock:
            slow = dict(self._slow_cache)

        snap = {
            "ts": round(now, 2),
            "beijing_time": datetime.fromtimestamp(now, tz=BEIJING).strftime("%Y-%m-%d %H:%M:%S"),
            "uptime_sec": int(uptime_sec),
            "loadavg": [round(load1, 2), round(load5, 2), round(load15, 2)],
            "cpu": {
                "total_pct": cpu_total_pct,
                "user_pct": cpu_user_pct,
                "sys_pct": cpu_sys_pct,
                "iowait_pct": cpu_iowait_pct,
                "per_core": per_core,
                "clusters": clusters,
            },
            "gpu": gpu_info,
            "memory": mem_info,
            "battery": battery_info,
            "thermals": thermals,
            "cooling": cooling,
            "disk_io": {
                "read_bps": round(total_r_bps, 1),
                "write_bps": round(total_w_bps, 1),
                "devices": disk_io,
            },
            "network": {
                "primary": "wlan0",
                "rx_bps": round(primary_rx_bps, 1),
                "tx_bps": round(primary_tx_bps, 1),
                "interfaces": net_ifaces,
                "ips": slow.get("ips", {}),
                "wifi": slow.get("wifi", {}),
                "netkeeper": slow.get("netkeeper", {}),
            },
            "display": {
                "dpms": dpms,
                "mutter_power_save": slow.get("mutter_power_save"),
                "brightness": bl_cur,
                "actual_brightness": bl_act,
                "max_brightness": bl_max,
                "percent": round(100.0 * bl_cur / bl_max) if bl_max else 0,
            },
            "hardware": {
                "led": self.led_animator.status(),
                "torch": {"level": torch_lvl, "max": torch_max},
                "audio": slow.get("audio", {}),
                "bluetooth": slow.get("bluetooth", {}),
            },
            "storage": slow.get("storage", []),
            "core_health": slow.get("core_health", {}),
            "desktop": slow.get("desktop", {"running": False, "state": "inactive"}),
            "claude_window": slow.get("claude_window", {}),
        }

        # Compact point for rolling charts
        soc_t = next((t["temp_c"] for t in thermals if t["id"] == "soc_thermal"), None)
        gpu_t = next((t["temp_c"] for t in thermals if t["id"] == "gpu"), None)
        bat_t = battery_info["temp_c"]
        hist_pt = {
            "ts": snap["ts"],
            "cpu": cpu_total_pct,
            "gpu": gpu_util,
            "gpu_mhz": gpu_info["cur_mhz"],
            "mem": mem_info["percent"],
            "rx": snap["network"]["rx_bps"],
            "tx": snap["network"]["tx_bps"],
            "dr": snap["disk_io"]["read_bps"],
            "dw": snap["disk_io"]["write_bps"],
            "soc_t": soc_t,
            "gpu_t": gpu_t,
            "bat_t": bat_t,
            "bat": cap,
            "in_w": input_w,
        }

        with self._lock:
            self.latest = snap
            self.history.append(hist_pt)
            subs = list(self._subscribers.values())

        payload = json.dumps(snap, separators=(",", ":"))
        for q, cond in subs:
            with cond:
                q.append(payload)
                cond.notify()
        return snap

    def _loop(self) -> None:
        while not self._stop.is_set():
            interval = 1.0 if self.is_active() else 10.0
            if self._wake_event.wait(timeout=interval):
                self._wake_event.clear()
            if self._stop.is_set():
                break
            try:
                self._sample_once()
            except Exception:
                pass

    def subscribe(self) -> tuple[collections.deque, threading.Condition]:
        q: collections.deque = collections.deque(maxlen=20)
        cond = threading.Condition()
        with self._lock:
            self._subscribers[id(q)] = (q, cond)
        self.mark_active()
        return q, cond

    def unsubscribe(self, q: collections.deque) -> None:
        with self._lock:
            self._subscribers.pop(id(q), None)

    def get_history(self) -> list[dict]:
        with self._lock:
            return list(self.history)

    def get_power_history(self, days: int = 7) -> dict:
        days = max(1, min(30, int(days)))
        now = time.time()
        cached = self._power_history_cache.get(days)
        if cached and now - cached[0] < 25.0:
            return cached[1]

        cutoff = now - days * 86400
        # 1. Parse UPower history-charge-*.dat
        samples_map: dict[int, tuple[float, str]] = {}
        if UPOWER_DIR.exists():
            for f in sorted(UPOWER_DIR.glob("history-charge-*.dat")):
                if "generic_id" in f.name:
                    continue
                for line in read_text(f).splitlines():
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    try:
                        ts = int(float(parts[0]))
                        pct = float(parts[1])
                        state = parts[2]
                    except ValueError:
                        continue
                    if ts >= cutoff and 0 <= pct <= 100:
                        samples_map[ts] = (round(pct, 1), state)

        # Append current live reading
        cur_cap = self.current_battery_pct()
        cur_st = read_text(BATTERY / "status").lower()
        samples_map[int(now)] = (float(cur_cap), cur_st)

        samples = [[ts, val[0], val[1]] for ts, val in sorted(samples_map.items())]
        # Downsample gracefully if huge (keep inflection points & min/max per bucket)
        if len(samples) > 1200:
            step = max(1, len(samples) // 900)
            reduced = []
            for i in range(0, len(samples), step):
                chunk = samples[i:i + step]
                lo = min(chunk, key=lambda x: x[1])
                hi = max(chunk, key=lambda x: x[1])
                for item in sorted({lo[0]: lo, hi[0]: hi}.values(), key=lambda x: x[0]):
                    reduced.append(item)
            if reduced[-1][0] != samples[-1][0]:
                reduced.append(samples[-1])
            samples = reduced

        # 2. Use cached incremental kernel charger disconnect/connect events
        if not self._charger_scan_done.is_set():
            self._charger_scan_done.wait(timeout=18.0)
        with self._lock:
            events = [(ets, kind) for ets, kind in self._charger_events if ets >= cutoff]

        outages = []
        open_start: float | None = None
        for ets, kind in events:
            if kind == "disconnect":
                if open_start is None:
                    open_start = ets
            elif kind == "connect":
                if open_start is not None:
                    dur = max(0.0, ets - open_start)
                    if dur >= 15.0:  # ignore <15s cable bounce
                        outages.append({"start": open_start, "end": ets, "ongoing": False})
                    open_start = None
        if open_start is not None:
            outages.append({"start": open_start, "end": now, "ongoing": True})

        # Enrich each outage with start/min/end battery % and Beijing formatted times
        enriched_outages = []
        total_outage_sec = 0.0
        for o in outages:
            s_ts, e_ts = o["start"], o["end"]
            dur = max(0.0, e_ts - s_ts)
            total_outage_sec += dur
            window = [pt[1] for pt in samples if s_ts - 600 <= pt[0] <= e_ts + 600]
            start_pct = window[0] if window else None
            min_pct = min(window) if window else None
            dt_s = datetime.fromtimestamp(s_ts, tz=BEIJING)
            dt_e = datetime.fromtimestamp(e_ts, tz=BEIJING)
            enriched_outages.append({
                "start": round(s_ts, 2),
                "end": round(e_ts, 2),
                "ongoing": o["ongoing"],
                "date": dt_s.strftime("%Y-%m-%d"),
                "start_str": dt_s.strftime("%m-%d %H:%M:%S"),
                "end_str": "持续断电中" if o["ongoing"] else dt_e.strftime("%m-%d %H:%M:%S"),
                "duration_sec": int(dur),
                "start_pct": start_pct,
                "min_pct": min_pct,
            })

        result = {
            "days": days,
            "generated_at": now,
            "charge_limit": read_int(CHARGER / "charge_control_end_threshold") or 0,
            "samples": samples,
            "outages": enriched_outages,
            "stats": {
                "outage_count": len(enriched_outages),
                "total_outage_sec": int(total_outage_sec),
                "min_battery": min((pt[1] for pt in samples), default=cur_cap),
                "max_battery": max((pt[1] for pt in samples), default=cur_cap),
                "current_battery": cur_cap,
            },
        }
        self._power_history_cache[days] = (now, result)
        return result

    def get_processes(self, sort_by: str = "cpu", limit: int = 60) -> list[dict]:
        now = time.monotonic()
        clk = os.sysconf("SC_CLK_TCK")
        ncpu = os.cpu_count() or 8
        uid_cache: dict[int, str] = {}
        rows = []
        new_prev: dict[int, tuple[int, float]] = {}

        for entry in PROC.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat_raw = (entry / "stat").read_text()
                lp = stat_raw.find("(")
                rp = stat_raw.rfind(")")
                if lp < 0 or rp < 0:
                    continue
                comm = stat_raw[lp + 1:rp]
                rest = stat_raw[rp + 2:].split()
                state = rest[0]
                utime = int(rest[11])
                stime = int(rest[12])
                rss_pages = int(rest[21])
                total_ticks = utime + stime
                new_prev[pid] = (total_ticks, now)

                cpu_pct = 0.0
                if pid in self._proc_prev:
                    prev_ticks, prev_t = self._proc_prev[pid]
                    dt = now - prev_t
                    if dt > 0.05:
                        cpu_pct = round(100.0 * max(0, total_ticks - prev_ticks) / (clk * dt), 1)
                        cpu_pct = min(cpu_pct, ncpu * 100.0)

                rss_mb = round(rss_pages * 4096 / (1024 ** 2), 1)
                st_info = entry.stat()
                uid = st_info.st_uid
                if uid not in uid_cache:
                    try:
                        uid_cache[uid] = pwd.getpwuid(uid).pw_name
                    except KeyError:
                        uid_cache[uid] = str(uid)
                cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
                rows.append({
                    "pid": pid,
                    "name": comm,
                    "user": uid_cache[uid],
                    "state": state,
                    "cpu_pct": cpu_pct,
                    "rss_mb": rss_mb,
                    "cmdline": cmd[:220] or f"[{comm}]",
                })
            except (OSError, ValueError, IndexError):
                continue

        self._proc_prev = new_prev
        if sort_by == "mem":
            rows.sort(key=lambda r: (r["rss_mb"], r["cpu_pct"]), reverse=True)
        elif sort_by == "pid":
            rows.sort(key=lambda r: r["pid"])
        else:
            rows.sort(key=lambda r: (r["cpu_pct"], r["rss_mb"]), reverse=True)
        return rows[:limit]


def list_services_and_timers() -> dict:
    # List active/loaded services
    rc, out, _ = run_cmd(
        ["/usr/bin/systemctl", "list-units", "--type=service", "--all", "--no-pager", "--no-legend", "--plain", "--output=json"],
        timeout=5.0,
    )
    services = []
    seen = set()
    if rc == 0 and out.strip():
        try:
            units = json.loads(out)
        except ValueError:
            units = []
        # Gather extra properties (MainPID, MemoryCurrent, ActiveEnterTimestamp) in one batch for running/core units
        target_names = []
        for u in units:
            name = u.get("unit", "")
            if not name:
                continue
            if name in CORE_SERVICES_META or name.startswith("frd-") or u.get("active") in ("active", "failed", "activating"):
                target_names.append(name)

        props_map: dict[str, dict] = {}
        if target_names:
            rc2, out2, _ = run_cmd(
                [
                    "/usr/bin/systemctl", "show",
                    "-p", "Id,MainPID,MemoryCurrent,ActiveEnterTimestamp,UnitFileState",
                    *target_names[:80],
                ],
                timeout=5.0,
            )
            if rc2 == 0:
                cur: dict[str, str] = {}
                for line in out2.splitlines() + [""]:
                    if not line.strip():
                        if "Id" in cur:
                            props_map[cur["Id"]] = cur
                        cur = {}
                    elif "=" in line:
                        k, v = line.split("=", 1)
                        cur[k] = v

        for u in units:
            name = u.get("unit", "")
            if not name or name in seen:
                continue
            # Skip old legacy frd-linux15..24 boot check inactive oneshot clutter unless active/failed
            if re.match(r"^frd-linux\d+-", name) and u.get("active") != "active":
                continue
            if name not in CORE_SERVICES_META and not name.startswith("frd-") and u.get("active") not in ("active", "failed"):
                continue
            seen.add(name)
            meta = CORE_SERVICES_META.get(name)
            category = meta[1] if meta else ("core" if name.startswith("frd-") else "system")
            zh_desc = meta[0] if meta else u.get("description", "")
            p = props_map.get(name, {})
            mem_raw = p.get("MemoryCurrent", "")
            mem_mb = round(int(mem_raw) / (1024 ** 2), 1) if mem_raw.isdigit() and int(mem_raw) < (1 << 50) else None
            pid_raw = p.get("MainPID", "0")
            pid = int(pid_raw) if pid_raw.isdigit() and int(pid_raw) > 0 else None
            services.append({
                "unit": name,
                "category": category,
                "title_zh": zh_desc,
                "description": u.get("description", ""),
                "load": u.get("load", ""),
                "active": u.get("active", ""),
                "sub": u.get("sub", ""),
                "pid": pid,
                "mem_mb": mem_mb,
                "enabled": p.get("UnitFileState", ""),
                "since": p.get("ActiveEnterTimestamp", ""),
                "protected": name in PROTECTED_NO_STOP,
            })

    # Sort: core first, then failed, then active
    order = {"core": 0, "system": 1}
    services.sort(key=lambda s: (order.get(s["category"], 2), 0 if s["active"] == "failed" else (1 if s["active"] == "active" else 2), s["unit"]))

    # Timers
    timers = []
    rc, out, _ = run_cmd(
        ["/usr/bin/systemctl", "list-timers", "--all", "--no-pager", "--no-legend", "--plain", "--output=json"],
        timeout=4.0,
    )
    if rc == 0 and out.strip():
        try:
            for t in json.loads(out):
                unit = t.get("unit", "")
                meta = CORE_SERVICES_META.get(unit)
                nxt = t.get("next")
                lst = t.get("last")
                timers.append({
                    "unit": unit,
                    "activates": t.get("activates", ""),
                    "title_zh": meta[0] if meta else unit,
                    "next_str": datetime.fromtimestamp(nxt / 1e6, tz=BEIJING).strftime("%m-%d %H:%M:%S") if isinstance(nxt, (int, float)) and nxt > 0 else "-",
                    "last_str": datetime.fromtimestamp(lst / 1e6, tz=BEIJING).strftime("%m-%d %H:%M:%S") if isinstance(lst, (int, float)) and lst > 0 else "-",
                })
        except ValueError:
            pass

    return {"services": services, "timers": timers}


def control_display(action: str) -> dict:
    """Reliable GNOME Mutter display wake/sleep reusing frd-power-key-display recovery logic."""
    pw = pwd.getpwnam("frd")
    bus_addr = f"unix:path=/run/user/{pw.pw_uid}/bus"
    base = [
        "/usr/bin/busctl", f"--address={bus_addr}", "--timeout=4",
    ]
    prop = [
        "org.gnome.Mutter.DisplayConfig",
        "/org/gnome/Mutter/DisplayConfig",
        "org.gnome.Mutter.DisplayConfig",
        "PowerSaveMode",
    ]

    def call(*args: str) -> tuple[int, str, str]:
        return run_cmd(base + list(args), timeout=5.0, user="frd")

    def is_dark() -> bool:
        req = read_int(BACKLIGHT / "brightness") or 0
        act = read_int(BACKLIGHT / "actual_brightness") or 0
        return req > 0 and act == 0

    def wait_off() -> None:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if read_text(PANEL_DPMS) == "Off":
                return
            time.sleep(0.05)

    rc, out, err = call("get-property", *prop)
    if rc != 0:
        _, svc_out, _ = run_cmd(["/usr/bin/systemctl", "is-active", "frd-native-standard15.service"], timeout=2.0)
        if svc_out.strip() != "active":
            raise RuntimeError("当前处于省电无头模式（GNOME 桌面已停），请先点击「🖥 GNOME 桌面」开启桌面")
        raise RuntimeError(f"Mutter D-Bus 不可用: {err.strip()}")
    mode = out.strip()
    want_sleep = (action == "sleep") or (action == "toggle" and mode == "i 0" and not is_dark())

    if want_sleep:
        rc, _, err = call("set-property", *prop, "i", "3")
        if rc != 0:
            raise RuntimeError(err.strip() or "Failed to sleep display")
        wait_off()
        return {"state": "Off", "mode": 3}

    for attempt in range(2):
        if mode == "i 0" or attempt:
            call("set-property", *prop, "i", "3")
            wait_off()
        rc, _, err = call("set-property", *prop, "i", "0")
        if rc != 0:
            raise RuntimeError(err.strip() or "Failed to wake display")
        time.sleep(0.9)
        if not is_dark():
            return {"state": "On", "mode": 0}
    return {"state": read_text(PANEL_DPMS), "mode": 0}


def get_gpu_residency() -> dict:
    raw = read_text(GPU / "trans_stat")
    rows = []
    total_ms = 0
    for line in raw.splitlines():
        m = re.match(r"^\s*\*?(\d+):\s+.*?\s+(\d+)\s*$", line)
        if m:
            freq_hz = int(m.group(1))
            ms = int(m.group(2))
            total_ms += ms
            rows.append({"mhz": freq_hz // 1_000_000, "ms": ms})
    for r in rows:
        r["pct"] = round(100.0 * r["ms"] / total_ms, 2) if total_ms > 0 else 0.0
    return {"rows": rows, "total_ms": total_ms}


def fetch_journal(unit: str = "", lines: int = 120, query: str = "") -> list[dict]:
    lines = max(10, min(400, int(lines)))
    cmd = ["/usr/bin/journalctl", "-n", str(lines), "--no-pager", "-o", "json"]
    if unit == "kernel":
        cmd.append("-k")
    elif unit and unit != "all":
        if not UNIT_RE.match(unit):
            raise ValueError("Invalid unit name")
        cmd.extend(["-u", unit])
    rc, out, _ = run_cmd(cmd, timeout=5.0)
    entries = []
    q_low = query.lower().strip()
    if rc == 0:
        for line in out.splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            msg = obj.get("MESSAGE", "")
            if isinstance(msg, list):
                msg = bytes(msg).decode("utf-8", "replace")
            else:
                msg = str(msg)
            if q_low and q_low not in msg.lower():
                continue
            ts_us = obj.get("__REALTIME_TIMESTAMP")
            ts_str = ""
            if ts_us and str(ts_us).isdigit():
                ts_str = datetime.fromtimestamp(int(ts_us) / 1e6, tz=BEIJING).strftime("%m-%d %H:%M:%S")
            entries.append({
                "time": ts_str,
                "unit": obj.get("_SYSTEMD_UNIT") or obj.get("SYSLOG_IDENTIFIER") or "kernel",
                "prio": int(obj.get("PRIORITY", 6)) if str(obj.get("PRIORITY", "6")).isdigit() else 6,
                "msg": msg[:1200],
            })
    return entries


def trigger_vibrate(pattern: str, led_animator: LedAnimator) -> None:
    def pulse(ms: int) -> None:
        if VIBRATOR.exists():
            try:
                write_sysfs(VIBRATOR, str(max(20, min(1500, ms))))
            except OSError:
                pass

    def worker() -> None:
        if pattern == "tap":
            pulse(120)
        elif pattern == "double":
            pulse(140)
            time.sleep(0.24)
            pulse(180)
        elif pattern == "sos":
            for ms in (120, 120, 120, 320, 320, 320, 120, 120, 120):
                pulse(ms)
                time.sleep(ms / 1000.0 + 0.14)
        elif pattern == "find_phone":
            prev_mode = led_animator.mode
            prev_color = list(led_animator.color)
            led_animator.apply("police")
            torch_p = LEDS / "torch/brightness"
            for _ in range(4):
                pulse(280)
                if torch_p.exists():
                    try:
                        write_sysfs(torch_p, "5")
                    except OSError:
                        pass
                time.sleep(0.25)
                if torch_p.exists():
                    try:
                        write_sysfs(torch_p, "0")
                    except OSError:
                        pass
                time.sleep(0.25)
            led_animator.apply(prev_mode, *prev_color)

    threading.Thread(target=worker, daemon=True, name="vibrate").start()


def make_handler(collector: TelemetryCollector, led_animator: LedAnimator, token: str):
    class PanelHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            # Quiet standard HTTP logs unless debug enabled
            if os.environ.get("FRD_PANEL_DEBUG") == "1":
                super().log_message(fmt, *args)

        def _is_authenticated(self) -> bool:
            hdr = self.headers.get("X-FRD-Token", "").strip()
            if hdr and hmac.compare_digest(hdr, token):
                return True
            raw_cookie = self.headers.get("Cookie", "")
            if raw_cookie:
                c = http_cookies.SimpleCookie()
                try:
                    c.load(raw_cookie)
                except http_cookies.CookieError:
                    pass
                morsel = c.get("frd_panel_token")
                if morsel and hmac.compare_digest(morsel.value, token):
                    return True
            return False

        def _send_json(self, code: int, data: dict | list, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > 256_000:
                return {}
            raw = self.rfile.read(length)
            try:
                val = json.loads(raw.decode("utf-8"))
                return val if isinstance(val, dict) else {}
            except (UnicodeDecodeError, ValueError):
                return {}

        def _serve_static(self, rel_path: str) -> None:
            if not rel_path or rel_path == "/":
                rel_path = "index.html"
            rel_path = rel_path.lstrip("/")
            target = (WEB_DIR / rel_path).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mime or "application/octet-stream") + ("; charset=utf-8" if (mime or "").startswith(("text/", "application/javascript")) else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            # Public cryptographic ping (verifies Honor 8 identity for LAN auto-routing!)
            if path == "/api/ping":
                nonce = (qs.get("nonce", [""])[0])[:64]
                sig = hmac.new(token.encode(), f"honor8-ping:{nonce}".encode(), hashlib.sha256).hexdigest() if nonce else ""
                snap = collector.latest or {}
                self._send_json(200, {
                    "ok": True,
                    "device": "honor8-frd-linux",
                    "hostname": collector.static_info["hostname"],
                    "lan_ip": snap.get("network", {}).get("ips", {}).get("wlan0"),
                    "uptime_sec": snap.get("uptime_sec"),
                    "sig": sig,
                })
                return

            if path == "/api/auth/status":
                self._send_json(200, {
                    "authenticated": self._is_authenticated(),
                    "via_router": self.headers.get("X-Honor8-Router") == "1",
                })
                return

            # Serve SPA static files freely (login overlay guards APIs if unauthenticated)
            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if not self._is_authenticated():
                self._send_json(401, {"error": "Unauthorized", "auth_required": True})
                return

            collector.mark_active()

            if path == "/api/info":
                self._send_json(200, {
                    "static": collector.static_info,
                    "latest": collector.latest,
                    "history": collector.get_history(),
                })
                return

            if path == "/api/snapshot":
                self._send_json(200, collector.latest or {})
                return

            if path == "/api/history":
                self._send_json(200, {"points": collector.get_history()})
                return

            if path == "/api/stream":
                self._handle_sse()
                return

            if path == "/api/term/ws":
                user = (qs.get("user", ["root"])[0] or "root").strip()
                cols = max(20, min(300, int((qs.get("cols", ["120"])[0]) or "120")))
                rows = max(8, min(120, int((qs.get("rows", ["32"])[0]) or "32")))
                self._handle_terminal_ws(user, cols, rows)
                return

            if path == "/api/power/history":
                days = int((qs.get("days", ["7"])[0]) or "7")
                self._send_json(200, collector.get_power_history(days))
                return

            if path == "/api/gpu/residency":
                self._send_json(200, get_gpu_residency())
                return

            if path == "/api/services":
                self._send_json(200, list_services_and_timers())
                return

            if path == "/api/services/logs":
                unit = qs.get("unit", [""])[0]
                lines = int(qs.get("lines", ["100"])[0] or "100")
                try:
                    self._send_json(200, {"entries": fetch_journal(unit, lines)})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/logs":
                unit = qs.get("unit", ["all"])[0]
                lines = int(qs.get("lines", ["120"])[0] or "120")
                query = qs.get("q", [""])[0]
                try:
                    self._send_json(200, {"entries": fetch_journal(unit, lines, query)})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/processes":
                sort_by = qs.get("sort", ["cpu"])[0]
                self._send_json(200, {"processes": collector.get_processes(sort_by=sort_by)})
                return

            if path == "/api/files/list":
                req_path = unquote(qs.get("path", ["/home/frd"])[0] or "/home/frd")
                self._handle_file_list(req_path)
                return

            if path == "/api/files/read":
                req_path = unquote(qs.get("path", [""])[0])
                self._handle_file_read(req_path)
                return

            if path == "/api/files/download":
                req_path = unquote(qs.get("path", [""])[0])
                self._handle_file_download(req_path)
                return

            self._send_json(404, {"error": "Unknown API endpoint"})

        def _handle_terminal_ws(self, target_user: str, cols: int, rows: int) -> None:
            if target_user not in ("root", "frd"):
                self._send_json(400, {"error": "仅支持 root 或 frd 终端会话"})
                return
            if self.headers.get("Upgrade", "").lower() != "websocket":
                self._send_json(426, {"error": "WebSocket upgrade required"})
                return
            ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
            if not ws_key:
                self._send_json(400, {"error": "Missing Sec-WebSocket-Key"})
                return

            accept = base64.b64encode(
                hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")

            self.close_connection = True
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                self.connection.settimeout(90.0)
            except OSError:
                pass
            handshake = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                "\r\n"
            )
            self.connection.sendall(handshake.encode("ascii"))

            send_lock = threading.Lock()
            sock = self.connection
            rfile = self.rfile

            def ws_send(opcode: int, data: bytes) -> bool:
                n = len(data)
                if n < 126:
                    hdr = bytes([0x80 | opcode, n])
                elif n < 65536:
                    hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
                else:
                    hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
                with send_lock:
                    try:
                        sock.sendall(hdr + data)
                        return True
                    except OSError:
                        return False

            def ws_read_exact(n: int) -> bytes | None:
                buf = bytearray()
                while len(buf) < n:
                    chunk = rfile.read(n - len(buf))
                    if not chunk:
                        return None
                    buf.extend(chunk)
                return bytes(buf)

            def ws_read_frame() -> tuple[int, bytes] | None:
                frag_opcode: int | None = None
                frag_buf = bytearray()
                while True:
                    head = ws_read_exact(2)
                    if not head:
                        return None
                    b1, b2 = head[0], head[1]
                    fin = bool(b1 & 0x80)
                    opcode = b1 & 0x0F
                    masked = bool(b2 & 0x80)
                    length = b2 & 0x7F
                    if length == 126:
                        ext = ws_read_exact(2)
                        if not ext:
                            return None
                        length = struct.unpack("!H", ext)[0]
                    elif length == 127:
                        ext = ws_read_exact(8)
                        if not ext:
                            return None
                        length = struct.unpack("!Q", ext)[0]
                    if length > 1_048_576:
                        return None
                    mask = ws_read_exact(4) if masked else None
                    if masked and not mask:
                        return None
                    payload = ws_read_exact(length) if length else b""
                    if payload is None:
                        return None
                    if masked and mask and payload:
                        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

                    # Control frames (close/ping/pong) may interleave fragmented data frames
                    if opcode >= 0x8:
                        return opcode, payload
                    if opcode != 0x0:
                        frag_opcode = opcode
                    frag_buf.extend(payload)
                    if fin:
                        return (frag_opcode or 0x1), bytes(frag_buf)

            def set_winsize(fd: int, r: int, c: int) -> None:
                try:
                    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(4, r), max(10, c), 0, 0))
                except OSError:
                    pass

            pw = pwd.getpwnam(target_user)
            shell_bin = "/usr/bin/zsh" if Path("/usr/bin/zsh").exists() else "/bin/bash"
            master_fd, slave_fd = pty.openpty()
            set_winsize(slave_fd, rows, cols)

            env = {
                "TERM": "xterm-256color",
                "COLORTERM": "truecolor",
                "LANG": "zh_CN.utf8",
                "LC_ALL": "zh_CN.utf8",
                "HOME": pw.pw_dir,
                "USER": pw.pw_name,
                "LOGNAME": pw.pw_name,
                "SHELL": shell_bin,
                "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            }

            def child_setup() -> None:
                os.setsid()
                try:
                    fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
                except OSError:
                    pass
                if pw.pw_uid != 0:
                    os.initgroups(pw.pw_name, pw.pw_gid)
                    os.setgid(pw.pw_gid)
                    os.setuid(pw.pw_uid)

            proc = None
            stop_evt = threading.Event()
            try:
                proc = subprocess.Popen(
                    [shell_bin, "-i", "-l"],
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    cwd=pw.pw_dir,
                    env=env,
                    preexec_fn=child_setup,
                    close_fds=True,
                )
            finally:
                os.close(slave_fd)

            def pty_pump() -> None:
                last_ping = time.monotonic()
                try:
                    while not stop_evt.is_set():
                        readable, _, _ = select.select([master_fd], [], [], 0.5)
                        if not readable:
                            if proc and proc.poll() is not None:
                                break
                            if time.monotonic() - last_ping >= 25.0:
                                last_ping = time.monotonic()
                                if not ws_send(0x9, b"ping"):
                                    break
                            continue
                        try:
                            data = os.read(master_fd, 4096)
                        except OSError as exc:
                            if exc.errno == errno.EIO:
                                break
                            raise
                        if not data:
                            break
                        if not ws_send(0x2, data):
                            break
                except OSError:
                    pass
                finally:
                    ws_send(0x8, b"")
                    stop_evt.set()
                    try:
                        sock.shutdown(socket.SHUT_RD)
                    except OSError:
                        pass

            pump_thread = threading.Thread(target=pty_pump, daemon=True, name="pty-ws-pump")
            pump_thread.start()

            try:
                while not stop_evt.is_set():
                    frame = ws_read_frame()
                    if frame is None:
                        break
                    opcode, payload = frame
                    if opcode == 0x8:  # Close
                        ws_send(0x8, b"")
                        break
                    if opcode == 0x9:  # Ping
                        ws_send(0xA, payload)
                        continue
                    if opcode == 0xA:  # Pong
                        continue
                    if opcode == 0x1:
                        text = payload.decode("utf-8", "replace")
                        if text.startswith("{"):
                            try:
                                msg = json.loads(text)
                                mtype = msg.get("type")
                                if mtype == "input":
                                    raw = str(msg.get("data", "")).encode("utf-8")
                                    if raw:
                                        os.write(master_fd, raw)
                                    continue
                                if mtype == "resize":
                                    nc = max(10, min(300, int(msg.get("cols", cols))))
                                    nr = max(4, min(120, int(msg.get("rows", rows))))
                                    set_winsize(master_fd, nr, nc)
                                    if proc and proc.poll() is None:
                                        try:
                                            os.killpg(os.getpgid(proc.pid), signal.SIGWINCH)
                                        except OSError:
                                            pass
                                    continue
                            except (ValueError, TypeError):
                                pass
                        os.write(master_fd, text.encode("utf-8"))
                    elif opcode == 0x2 and payload:
                        os.write(master_fd, payload)
            except OSError:
                pass
            finally:
                stop_evt.set()
                if proc and proc.poll() is None:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.2)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                        except OSError:
                            pass
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                try:
                    os.close(master_fd)
                except OSError:
                    pass

        def _handle_sse(self) -> None:
            self.close_connection = True
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                self.connection.settimeout(90.0)
            except OSError:
                pass
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            q, cond = collector.subscribe()
            try:
                if collector.latest:
                    init_payload = json.dumps(collector.latest, separators=(",", ":"))
                    self.wfile.write(f"event: telemetry\ndata: {init_payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                while True:
                    with cond:
                        if not q:
                            cond.wait(timeout=15.0)
                        items = list(q)
                        q.clear()
                    if not items:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    for item in items:
                        self.wfile.write(f"event: telemetry\ndata: {item}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                collector.unsubscribe(q)

        def _handle_file_list(self, req_path: str) -> None:
            try:
                p = Path(req_path).resolve()
            except OSError:
                self._send_json(400, {"error": "无效路径"})
                return
            if not p.exists() or not p.is_dir():
                self._send_json(404, {"error": "目录不存在"})
                return
            items = []
            try:
                for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:250]:
                    try:
                        st = entry.lstat()
                        items.append({
                            "name": entry.name,
                            "path": str(entry),
                            "is_dir": entry.is_dir(),
                            "is_link": entry.is_symlink(),
                            "size": st.st_size,
                            "mtime": int(st.st_mtime),
                            "mode": oct(st.st_mode)[-4:],
                        })
                    except OSError:
                        continue
            except PermissionError:
                self._send_json(403, {"error": "无权读取该目录"})
                return
            self._send_json(200, {
                "path": str(p),
                "parent": str(p.parent) if str(p) != "/" else None,
                "items": items,
            })

        def _handle_file_read(self, req_path: str) -> None:
            try:
                p = Path(req_path).resolve()
            except OSError:
                self._send_json(400, {"error": "无效路径"})
                return
            if str(p) in SENSITIVE_PATHS:
                self._send_json(403, {"error": "该敏感凭证文件禁止通过面板读取"})
                return
            if not p.is_file():
                self._send_json(404, {"error": "文件不存在"})
                return
            size = p.stat().st_size
            try:
                with p.open("rb") as fh:
                    raw = fh.read(262_144)
                if b"\x00" in raw[:4096]:
                    self._send_json(415, {"error": "二进制文件不支持在线预览，请点击下载"})
                    return
                self._send_json(200, {
                    "path": str(p),
                    "size": size,
                    "truncated": size > 262_144,
                    "content": raw.decode("utf-8", "replace"),
                })
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})

        def _handle_file_download(self, req_path: str) -> None:
            try:
                p = Path(req_path).resolve()
            except OSError:
                self._send_json(400, {"error": "无效路径"})
                return
            if str(p) in SENSITIVE_PATHS or not p.is_file():
                self._send_json(403, {"error": "禁止访问或文件不存在"})
                return
            size = p.stat().st_size
            if size > 50 * 1024 * 1024:
                self._send_json(413, {"error": "文件超过 50MB 限制，请使用 scp honor8 下载"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with p.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, length=65536)

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            body = self._read_json_body()

            if path == "/api/auth/login":
                provided = str(body.get("token", "")).strip()
                if provided and hmac.compare_digest(provided, token):
                    cookie = f"frd_panel_token={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000"
                    self._send_json(200, {"ok": True}, extra_headers={"Set-Cookie": cookie})
                else:
                    self._send_json(401, {"ok": False, "error": "访问令牌错误"})
                return

            if not self._is_authenticated():
                self._send_json(401, {"error": "Unauthorized", "auth_required": True})
                return

            collector.mark_active()

            try:
                if path == "/api/control/charge-limit":
                    val = str(body.get("limit", "")).strip()
                    if val not in ("off", "0", "100") and not (val.isdigit() and 50 <= int(val) <= 99):
                        self._send_json(400, {"error": "请输入 off、50–99 或 100"})
                        return
                    rc, out, err = run_cmd(["/usr/local/sbin/frd-charge-limit", val], timeout=5.0)
                    if rc != 0:
                        self._send_json(500, {"error": err.strip() or out.strip()})
                        return
                    self._send_json(200, {"ok": True, "output": out.strip(), "limit": read_int(CHARGER / "charge_control_end_threshold")})
                    return

                if path == "/api/control/backlight":
                    bl_max = read_int(BACKLIGHT / "max_brightness") or 9960
                    if "percent" in body:
                        pct = max(0, min(100, int(body["percent"])))
                        raw = round(bl_max * pct / 100)
                    else:
                        raw = max(0, min(bl_max, int(body.get("raw", 3000))))
                    write_sysfs(BACKLIGHT / "brightness", str(raw))
                    self._send_json(200, {"ok": True, "brightness": raw, "percent": round(100 * raw / bl_max)})
                    return

                if path == "/api/control/display":
                    action = str(body.get("action", "toggle"))
                    if action not in ("wake", "sleep", "toggle"):
                        self._send_json(400, {"error": "无效操作"})
                        return
                    res = control_display(action)
                    self._send_json(200, {"ok": True, **res})
                    return

                if path == "/api/control/led":
                    mode = str(body.get("mode", "off"))
                    r = int(body.get("r", 0))
                    g = int(body.get("g", 210))
                    b = int(body.get("b", 255))
                    res = led_animator.apply(mode, r, g, b)
                    self._send_json(200, {"ok": True, "led": res})
                    return

                if path == "/api/control/torch":
                    mx = read_int(LEDS / "torch/max_brightness") or 9
                    lvl = max(0, min(mx, int(body.get("level", 0))))
                    write_sysfs(LEDS / "torch/brightness", str(lvl))
                    self._send_json(200, {"ok": True, "level": lvl})
                    return

                if path == "/api/control/vibrate":
                    pattern = str(body.get("pattern", "tap"))
                    if pattern not in ("tap", "double", "sos", "find_phone"):
                        self._send_json(400, {"error": "无效震动模式"})
                        return
                    trigger_vibrate(pattern, led_animator)
                    self._send_json(200, {"ok": True, "pattern": pattern})
                    return

                if path == "/api/control/audio":
                    env = {"XDG_RUNTIME_DIR": "/run/user/1000", "PATH": "/usr/bin:/bin"}
                    if "volume" in body and body["volume"] is not None:
                        vol = max(0, min(100, int(body["volume"])))
                        run_cmd(["/usr/bin/wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol / 100.0:.2f}"], timeout=3.0, user="frd", env=env)
                    if "mute" in body and body["mute"] is not None:
                        flag = "1" if body["mute"] else "0"
                        run_cmd(["/usr/bin/wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag], timeout=3.0, user="frd", env=env)
                    rc, out, _ = run_cmd(["/usr/bin/wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=3.0, user="frd", env=env)
                    collector._refresh_slow()
                    self._send_json(200, {"ok": True, "raw": out.strip()})
                    return

                if path == "/api/control/netkeeper":
                    rc, out, err = run_cmd(["/usr/bin/systemctl", "start", "frd-campus-netkeeper.service"], timeout=25.0)
                    logs = fetch_journal("frd-campus-netkeeper.service", 8)
                    collector._refresh_slow()
                    self._send_json(200, {"ok": rc == 0, "stderr": err.strip(), "logs": logs})
                    return

                if path == "/api/control/desktop":
                    action = str(body.get("action", "")).strip()
                    if action not in ("start", "stop"):
                        self._send_json(400, {"error": "无效操作，仅支持 start 或 stop"})
                        return
                    if action == "stop":
                        rc, _, err = run_cmd(
                            ["/usr/bin/systemctl", "stop", "frd-native-desktop.target"],
                            timeout=60.0,
                        )
                        run_cmd(
                            ["/usr/bin/systemctl", "reset-failed", "frd-native-standard15.service"],
                            timeout=5.0,
                        )
                        if (read_int(BACKLIGHT / "actual_brightness") or 0) > 0:
                            try:
                                write_sysfs(BACKLIGHT / "brightness", "0")
                            except OSError:
                                pass
                        collector._refresh_slow()
                        collector._sample_once()
                        self._send_json(200 if rc == 0 else 500, {
                            "ok": rc == 0,
                            "running": False,
                            "state": "inactive",
                            "error": err.strip() if rc != 0 else "",
                        })
                        return
                    run_cmd(
                        ["/usr/bin/systemctl", "reset-failed", "frd-native-standard15.service"],
                        timeout=5.0,
                    )
                    rc, _, err = run_cmd(
                        ["/usr/bin/systemctl", "start", "--no-block", "frd-native-desktop.target"],
                        timeout=10.0,
                    )
                    collector._refresh_slow()
                    collector._sample_once()
                    self._send_json(200 if rc == 0 else 500, {
                        "ok": rc == 0,
                        "running": True,
                        "state": "activating",
                        "error": err.strip() if rc != 0 else "",
                    })
                    return

                if path == "/api/services/action":
                    unit = str(body.get("unit", "")).strip()
                    action = str(body.get("action", "")).strip()
                    if not UNIT_RE.match(unit) or action not in ("start", "stop", "restart"):
                        self._send_json(400, {"error": "非法的服务名或操作"})
                        return
                    if unit in PROTECTED_NO_STOP and action == "stop":
                        self._send_json(403, {"error": f"{unit} 为核心远程守护服务，禁止直接停止以防失联"})
                        return
                    if unit == "frd-panel.service" and action == "restart":
                        threading.Timer(0.6, lambda: run_cmd(["/usr/bin/systemctl", "restart", "frd-panel.service"], timeout=10.0)).start()
                        self._send_json(200, {"ok": True, "message": "面板服务将在 1 秒内重启"})
                        return
                    rc, out, err = run_cmd(["/usr/bin/systemctl", action, unit], timeout=15.0)
                    collector._refresh_slow()
                    self._send_json(200 if rc == 0 else 500, {"ok": rc == 0, "stdout": out.strip(), "error": err.strip()})
                    return

                if path == "/api/processes/signal":
                    pid = int(body.get("pid", 0))
                    if pid <= 1 or pid == os.getpid():
                        self._send_json(403, {"error": "禁止向核心系统进程或面板自身发送信号"})
                        return
                    comm = read_text(PROC / str(pid) / "comm")
                    if comm in ("sshd", "systemd", "dbus-daemon", "NetworkManager"):
                        self._send_json(403, {"error": f"保护进程 ({comm}) 不允许从面板终止"})
                        return
                    os.kill(pid, signal.SIGTERM)
                    self._send_json(200, {"ok": True, "pid": pid, "name": comm})
                    return

                if path == "/api/shell/exec":
                    cmd = str(body.get("cmd", "")).strip()
                    if not cmd:
                        self._send_json(400, {"error": "命令不能为空"})
                        return
                    t0 = time.monotonic()
                    rc, out, err = run_cmd(
                        ["/bin/bash", "-lc", cmd],
                        timeout=18.0,
                        env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "TERM": "dumb", "LANG": "C.UTF-8"},
                    )
                    elapsed_ms = round((time.monotonic() - t0) * 1000)
                    self._send_json(200, {
                        "ok": rc == 0,
                        "returncode": rc,
                        "elapsed_ms": elapsed_ms,
                        "stdout": out[:131072],
                        "stderr": err[:32768],
                    })
                    return

                self._send_json(404, {"error": "Unknown POST endpoint"})
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})

    return PanelHandler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    token = load_or_create_token()
    led_animator = LedAnimator()
    collector = TelemetryCollector(led_animator)
    collector.start()

    handler_cls = make_handler(collector, led_animator, token)
    server = ReusableThreadingHTTPServer((DEFAULT_HOST, DEFAULT_PORT), handler_cls)

    def shutdown_handler(*_) -> None:
        collector.stop()
        led_animator.apply("off")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    print(f"FRD Panel listening on http://{DEFAULT_HOST}:{DEFAULT_PORT} (web={WEB_DIR})", flush=True)
    try:
        server.serve_forever()
    finally:
        collector.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
