#!/usr/bin/python3
"""Toggle the Honor 8 panel from releases of its dedicated PMIC power key."""

import fcntl
import os
from pathlib import Path
import pwd
import stat
import struct
import subprocess
import time

DEVICE = Path('/dev/input/by-path/platform-fff34000.pmic:ponkey@b1-event')
EVENT = struct.Struct('@llHHi')
EV_SYN = 0
EV_KEY = 1
SYN_REPORT = 0
SYN_DROPPED = 3
KEY_POWER = 116
EVIOCGRAB = 0x40044590
MAX_TAP_US = 1_000_000
DISPLAY = 'org.gnome.Mutter.DisplayConfig'
DISPLAY_PATH = '/org/gnome/Mutter/DisplayConfig'
BACKLIGHT = Path('/sys/class/backlight/lcd_backlight0')
PANEL_DPMS = Path('/sys/class/drm/card0-DSI-1/dpms')


class PowerTap:
    def __init__(self):
        self.pressed_at = None
        self.dropped = False

    def event(self, sec, usec, kind, code, value):
        if kind == EV_SYN and code == SYN_DROPPED:
            self.pressed_at = None
            self.dropped = True
        if self.dropped:
            if kind == EV_SYN and code == SYN_REPORT:
                self.dropped = False
            return False
        if kind != EV_KEY or code != KEY_POWER:
            return False
        now = sec * 1_000_000 + usec
        if value == 1:
            self.pressed_at = now
        elif value == 0:
            pressed_at = self.pressed_at
            self.pressed_at = None
            return pressed_at is not None and 0 <= now - pressed_at < MAX_TAP_US
        return False


def panel_is_unexpectedly_dark():
    try:
        requested = int((BACKLIGHT / 'brightness').read_text())
        actual = int((BACKLIGHT / 'actual_brightness').read_text())
    except (OSError, ValueError):
        return False
    return requested > 0 and actual == 0


def wait_for_panel_off():
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        try:
            if PANEL_DPMS.read_text().strip() == 'Off':
                return
        except OSError:
            return
        time.sleep(0.05)


def toggle_display(account):
    address = f'unix:path=/run/user/{account.pw_uid}/bus'
    command = ['/usr/bin/busctl', '--address=' + address, '--timeout=4']
    credentials = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    prop = [DISPLAY, DISPLAY_PATH, DISPLAY, 'PowerSaveMode']

    def call(action, *args):
        return subprocess.run(command + [action, *prop, *args], check=True,
                              capture_output=True, text=True, timeout=5, **credentials)

    mode = call('get-property').stdout.strip()
    if mode not in ('i 0', 'i 1', 'i 2', 'i 3'):
        raise RuntimeError(f'Mutter reported unsupported power mode: {mode!r}')
    if mode == 'i 0' and not panel_is_unexpectedly_dark():
        call('set-property', 'i', '3')
        print('Power key requested display off', flush=True)
        return

    # A panel blank can complete after Mutter processes the wake request.
    # Cycle DPMS if Mutter still thinks a dark panel is already on.
    for attempt in range(2):
        if mode == 'i 0' or attempt:
            print('Power key recovering a dark panel', flush=True)
            call('set-property', 'i', '3')
            wait_for_panel_off()
        call('set-property', 'i', '0')
        time.sleep(1.0)
        if not panel_is_unexpectedly_dark():
            print('Power key requested display on', flush=True)
            return
    raise RuntimeError('panel backlight stayed off after wake and one retry')


def main():
    account = pwd.getpwnam('frd')
    event = DEVICE.resolve(strict=True)
    if event.parent != Path('/dev/input') or not event.name.removeprefix('event').isdigit():
        raise RuntimeError('unexpected evdev path')
    sysfs = Path('/sys/class/input') / event.name
    if ((sysfs / 'device/name').read_text().strip() != 'hisi_on' or
        (sysfs / 'device/phys').read_text().strip() != 'hisi_on/input0' or
        (sysfs / 'device/capabilities/key').read_text().split() != ['10000000000000', '0']):
        raise RuntimeError('expected a dedicated KEY_POWER device')
    fd = os.open(event, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        dev = f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}'
        if not stat.S_ISCHR(info.st_mode) or dev != (sysfs / 'dev').read_text().strip():
            raise RuntimeError('event device changed during open')
        # Keep GNOME and logind from acting on the same press. Closing the fd
        # releases the key automatically. The PMIC independently handles reset.
        fcntl.ioctl(fd, EVIOCGRAB, 1)
        print('Listening on the dedicated Honor 8 power key', flush=True)
        tap = PowerTap()
        while data := os.read(fd, EVENT.size * 32):
            for row in EVENT.iter_unpack(data):
                if tap.event(*row):
                    try:
                        toggle_display(account)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                        detail = getattr(error, 'stderr', None) or str(error)
                        print(f'Power key: {detail.strip()}', flush=True)
        raise OSError('power-key input closed')
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
