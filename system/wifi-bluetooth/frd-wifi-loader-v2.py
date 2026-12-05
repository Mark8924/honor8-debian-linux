#!/usr/bin/python3
"""Explicitly registered FRD kernels only; no legacy or build-number fallback.

Deployment is separate. --check reads and verifies without loading modules or
changing the link. New builds require a reviewed manifest registration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import time


class GateError(RuntimeError):
    pass


def trusted_bytes(path, root_owned=True):
    """Open once, reject symlink/nonregular/untrusted-writable files."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise GateError('not a regular file: '+str(path))
        if root_owned and (info.st_uid != 0 or info.st_mode & 0o022):
            raise GateError('file must be root-owned and not group/other writable: '+str(path))
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def validate_registry(registry):
    if not isinstance(registry, dict):
        raise GateError('registry must be an object')
    if registry.get('schema_version') != 1:
        raise GateError('unsupported registry schema')
    entries = registry.get('kernels')
    if not isinstance(entries, list) or not entries:
        raise GateError('empty kernel registry')
    ids, identities = set(), set()
    for entry in entries:
        fields = ['id', 'kernel_release', 'uname_version', 'compile_identity']
        if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) or not entry[k] or '\n' in entry[k] for k in fields):
            raise GateError('invalid kernel identity')
        if not re.fullmatch(r'[A-Za-z0-9_.+-]+', entry['kernel_release']):
            raise GateError('invalid kernel release')
        if not re.fullmatch(r'\([A-Za-z0-9_.+-]+@[A-Za-z0-9_.+-]+\)', entry['compile_identity']):
            raise GateError('compile identity must be exact (builder@host)')
        identity = tuple(entry[k] for k in fields[1:])
        if entry['id'] in ids or identity in identities:
            raise GateError('duplicate kernel registration')
        ids.add(entry['id']); identities.add(identity)
        modules = entry.get('modules')
        if (not isinstance(modules, list) or not all(isinstance(m, dict) for m in modules)
                or [m.get('name') for m in modules] != ['dev_wifi', 'bcmdhd']):
            raise GateError('expected ordered dev_wifi and bcmdhd modules')
        for module in modules:
            path = PurePosixPath(module.get('path', ''))
            prefix = PurePosixPath('/usr/lib/modules') / entry['kernel_release'] / 'extra'
            if (not path.is_absolute() or '..' in path.parts or path.parts[:len(prefix.parts)] != prefix.parts
                    or path.name != module['name']+'.ko'):
                raise GateError('invalid module path')
            if not re.fullmatch(r'[0-9a-f]{64}', module.get('sha256', '')):
                raise GateError('invalid module SHA256')
    return entries


def select_kernel(registry, release, version, proc_version):
    matches = [entry for entry in validate_registry(registry)
               if entry['kernel_release'] == release and entry['uname_version'] == version
               and entry['compile_identity'] in proc_version]
    if len(matches) != 1:
        raise GateError('kernel identity is not uniquely registered; refusing module fallback')
    return matches[0]


def verify_modules(entry, reader=trusted_bytes):
    # Validate both files before loading either one.
    for module in entry['modules']:
        actual = hashlib.sha256(reader(module['path'])).hexdigest()
        if actual != module['sha256']:
            raise GateError('module hash mismatch: '+module['name'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, default=Path('/etc/frd/wifi-kernels-v2.json'))
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise GateError('must run as root')
    registry = json.loads(trusted_bytes(args.manifest))
    uname = os.uname()
    entry = select_kernel(registry, uname.release, uname.version, Path('/proc/version').read_text())
    verify_modules(entry)
    print('FRD_WIFI_REGISTERED_KERNEL='+entry['id'], flush=True)
    if args.check:
        print('FRD_WIFI_HASH_VALIDATION=PASS', flush=True)
        return
    for module in entry['modules']:
        if not (Path('/sys/module')/module['name']).is_dir():
            subprocess.run(['/usr/sbin/insmod', module['path']], check=True, timeout=15)
    deadline = time.monotonic()+20
    while not Path('/sys/class/net/wlan0').exists():
        if time.monotonic() >= deadline:
            raise GateError('wlan0 did not appear')
        time.sleep(0.25)
    subprocess.run(['/usr/sbin/ip', 'link', 'set', 'wlan0', 'up'], check=True, timeout=8)
    print('FRD_WIFI_MODULES_READY=YES', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (GateError, OSError, ValueError, subprocess.SubprocessError) as error:
        print('FRD_WIFI_REFUSED: '+str(error), file=sys.stderr, flush=True)
        raise SystemExit(78)
