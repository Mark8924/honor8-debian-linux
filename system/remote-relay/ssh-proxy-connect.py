"""Select a verified LAN route for Honor 8, with the Aliyun relay as fallback."""

import ipaddress
import json
import os
import socket
import subprocess
import sys


ALIYUN_SSH = (
    '/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
    '-o', 'ConnectTimeout=4',
)
PHONE_KEY_ALIAS = os.environ.get('HONOR8_KEY_ALIAS', 'honor8-lan')
LAN_RANGES = tuple(ipaddress.IPv4Network(cidr) for cidr in
                   ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def read_output(args, timeout):
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return b''


def reported_address():
    RELAY_ALIAS = os.environ.get('HONOR8_RELAY_ALIAS', 'relay')
    status = read_output((*ALIYUN_SSH, RELAY_ALIAS, 'cat',
                          '/var/lib/frd-honor8-relay/status/current.json'), timeout=5)
    try:
        address = ipaddress.IPv4Address(json.loads(status)['lan_ip'])
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None
    return str(address) if any(address in network for network in LAN_RANGES) else None


def ed25519_keys(output):
    keys = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] == b'ssh-ed25519':
            keys.add(fields[2])
    return keys


def trusted_direct_address():
    address = reported_address()
    if address is None:
        return None
    trusted = ed25519_keys(read_output(
        ('/usr/bin/ssh-keygen', '-F', PHONE_KEY_ALIAS), timeout=1))
    if not trusted:
        return None
    observed = ed25519_keys(read_output(
        ('/usr/bin/ssh-keyscan', '-4', '-T', '1', '-t', 'ed25519', address), timeout=2))
    return address if trusted & observed else None


def pass_connection(connection):
    # ProxyUseFdpass gives this process a Unix socket on stdout for SCM_RIGHTS.
    with socket.socket(fileno=os.dup(sys.stdout.fileno())) as control:
        socket.send_fds(control, [b'\0'], [connection.fileno()])


def cloud_stdio():
    result = subprocess.run((*ALIYUN_SSH, '-W', '127.0.0.1:22442', os.environ.get('HONOR8_RELAY_ALIAS', 'relay')), check=False)
    if result.returncode:
        print('Honor 8：未能通过阿里云连上手机。', file=sys.stderr, flush=True)
    return result.returncode


def main():
    address = trusted_direct_address()
    if address is not None:
        try:
            direct = socket.create_connection((address, 22), timeout=2)
        except OSError:
            direct = None
        if direct is not None:
            with direct:
                direct.settimeout(None)
                direct.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                print(f'Honor 8：内网直连 {address}', file=sys.stderr, flush=True)
                pass_connection(direct)
            return 0

    print('Honor 8：使用阿里云中继', file=sys.stderr, flush=True)
    client, relay = socket.socketpair()
    with client, relay:
        # The relay lives for the SSH stream. Closing the passed socket ends it.
        subprocess.Popen((sys.executable, __file__, '--cloud-stdio'), stdin=relay, stdout=relay)
        pass_connection(client)
    return 0


if __name__ == '__main__':
    raise SystemExit(cloud_stdio() if sys.argv[1:] == ['--cloud-stdio'] else main())
