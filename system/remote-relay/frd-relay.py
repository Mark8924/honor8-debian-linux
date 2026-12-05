#!/usr/bin/python3
"""Report the current route and maintain the Honor 8's reverse SSH & Panel connections."""

import ipaddress
import json
import os
from pathlib import Path
import select
import signal
import subprocess


HOST = os.environ.get("FRD_RELAY_HOST", "relay.example.com")
ACCOUNT = "frd-honor8-relay"
REVERSE_PORT = 22442
PANEL_REVERSE_PORT = 22899
PANEL_LOCAL_PORT = 8899
CONFIG = Path(os.environ.get("FRD_RELAY_CONFIG_DIR", "/etc/frd/relay"))


def route_to_relay():
    result = subprocess.run(
        ["/usr/sbin/ip", "-4", "-j", "route", "get", HOST],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        return None
    route = json.loads(result.stdout)[0]
    address = route.get("prefsrc") or route.get("src")
    if not address or route.get("dev") == "lo":
        return None
    return str(ipaddress.IPv4Address(address)), route["dev"], route.get("gateway")


def start_ssh(address):
    return subprocess.Popen(
        ["/usr/bin/ssh", "-4", "-T", "-F", "/dev/null", "-b", address,
         "-i", str(CONFIG / "id_ed25519"),
         "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
         "-o", "StrictHostKeyChecking=yes",
         "-o", "HostKeyAlgorithms=ssh-ed25519",
         "-o", f"HostKeyAlias={HOST}",
         "-o", f"UserKnownHostsFile={CONFIG / 'known_hosts'}",
         "-o", "GlobalKnownHostsFile=/dev/null",
         "-o", "ConnectTimeout=7", "-o", "ServerAliveInterval=12",
         "-o", "ServerAliveCountMax=2", "-o", "ExitOnForwardFailure=yes",
         "-R", f"127.0.0.1:{REVERSE_PORT}:127.0.0.1:22",
         "-R", f"127.0.0.1:{PANEL_REVERSE_PORT}:127.0.0.1:{PANEL_LOCAL_PORT}",
         f"{ACCOUNT}@{HOST}", "frd-honor8-relay"],
        stdin=subprocess.PIPE,
    )


def stop_ssh(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    try:
        process.stdin.close()
    except BrokenPipeError:
        pass


def serve():
    read_fd, write_fd = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.set_wakeup_fd(write_fd)
    signal.signal(signal.SIGHUP, lambda *_: None)
    process = None
    route = None
    update = True
    try:
        while True:
            if process is None or process.poll() is not None or update:
                current = route_to_relay()
                if process is not None and (process.poll() is not None or current != route):
                    stop_ssh(process)
                    process = None
                route = current
                if route is not None:
                    address, interface, _ = route
                    if process is None:
                        process = start_ssh(address)
                    try:
                        report = json.dumps({"lan_ip": address, "interface": interface})
                        process.stdin.write((report + "\n").encode())
                        process.stdin.flush()
                    except BrokenPipeError:
                        stop_ssh(process)
                        process = None
            readable, _, _ = select.select([read_fd], [], [], 10)
            update = bool(readable)
            if update:
                os.read(read_fd, 4096)
    finally:
        signal.set_wakeup_fd(-1)
        os.close(read_fd)
        os.close(write_fd)
        if process is not None:
            stop_ssh(process)


if __name__ == "__main__":
    serve()
