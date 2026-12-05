#!/usr/bin/python3
"""Store the latest validated report for the relay's restricted SSH session."""

from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile


DIRECTORY = Path("/var/lib/frd-honor8-relay/status")
PORT = 22442


def record(status):
    with tempfile.NamedTemporaryFile(mode="w", prefix=".current-", dir=DIRECTORY,
                                     delete=False) as target:
        path = Path(target.name)
        try:
            json.dump(status, target, indent=2)
            target.write("\n")
            target.flush()
            os.replace(path, DIRECTORY / "current.json")
        finally:
            path.unlink(missing_ok=True)


def receive():
    if os.environ.get("SSH_ORIGINAL_COMMAND") != "frd-honor8-relay":
        raise SystemExit("Honor 8 relay only")
    peer = str(ipaddress.ip_address(os.environ["SSH_CONNECTION"].split()[0]))
    while line := sys.stdin.buffer.readline(512):
        try:
            if not line.endswith(b"\n"):
                raise ValueError("invalid report")
            payload = json.loads(line)
            if not isinstance(payload, dict) or set(payload) != {"lan_ip", "interface"}:
                raise ValueError("unexpected fields")
            address = str(ipaddress.IPv4Address(payload["lan_ip"]))
            interface = payload["interface"]
            if not isinstance(interface, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", interface):
                raise ValueError("invalid interface")
        except (ValueError, TypeError):
            raise SystemExit("Invalid Honor 8 status report") from None
        record({
            "lan_ip": address,
            "interface": interface,
            "source_seen_by_aliyun": peer,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "reverse_port": PORT,
        })


if __name__ == "__main__":
    receive()
