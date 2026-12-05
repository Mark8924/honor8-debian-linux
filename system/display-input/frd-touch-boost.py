#!/usr/bin/python3
"""Request short stock CPU and GPU boosts from built-in touchscreen activity."""

import argparse
import os
from pathlib import Path
import select
import signal
import stat
import struct
import time

TOUCH = Path('/dev/input/by-path/platform-huawei_touch-event')
INPUT = Path('/sys/class/input')
GPU = Path('/sys/class/devfreq/gpufreq')
GPU_COOLING = Path('/sys/class/thermal/cooling_device0')
CPU = Path('/sys/devices/system/cpu/cpufreq')
DPMS = Path('/sys/class/drm/card0-DSI-1/dpms')
STATE = Path('/run/frd-touch-boost/gpu-floor')
EVENT = struct.Struct('@llHHi')
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
BTN_TOUCH = 330
TOUCH_POSITION = {0, 1, 53, 54}
GPU_TAIL = 0.20
CPU_PULSE_INTERVAL = 0.065
GUARD_INTERVAL = 0.05
TOUCH_NOISE = 3


def read(path):
    return path.read_text().strip()


def write(path, value):
    path.write_text(f'{value}\n')


def open_touch():
    path = TOUCH.resolve(strict=True)
    if path.parent != TOUCH.parent.parent or not path.name.removeprefix('event').isdigit():
        raise RuntimeError('unexpected touchscreen event path')
    sysfs = INPUT / path.name
    if read(sysfs / 'device/name') != 'huawei,touchscreen' or read(sysfs / 'device/properties') != '2':
        raise RuntimeError('expected the direct Huawei touchscreen')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    info = os.fstat(fd)
    device = f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}'
    if not stat.S_ISCHR(info.st_mode) or device != read(sysfs / 'dev'):
        os.close(fd)
        raise RuntimeError('touchscreen changed during open')
    return fd


class TouchActivity:
    def __init__(self):
        self.down = False
        self.started = False
        self.dropped = False
        self.positions = {}
        self.previous = {}

    def event(self, kind, code, value):
        if kind == EV_SYN and code == SYN_DROPPED:
            self.down = self.started = False
            self.dropped = True
            self.positions.clear()
            self.previous.clear()
        elif kind == EV_SYN and code == SYN_REPORT:
            activity = self.started
            if self.down and not self.dropped:
                for axis, positions in self.positions.items():
                    previous = self.previous.get(axis, [])
                    if len(previous) != len(positions) or any(
                        abs(a - b) >= TOUCH_NOISE for a, b in zip(previous, positions)
                    ):
                        self.previous[axis] = positions
                        activity = True
            self.positions.clear()
            self.started = self.dropped = False
            return activity
        elif not self.dropped:
            if kind == EV_KEY and code == BTN_TOUCH:
                self.started = bool(value) and not self.down
                self.down = bool(value)
                if not self.down:
                    self.previous.clear()
            elif kind == EV_ABS and code in TOUCH_POSITION:
                self.positions.setdefault(code, []).append(value)
        return False


def reset_floor():
    try:
        original, requested = (int(v) for v in read(STATE).split())
    except FileNotFoundError:
        return
    if int(read(GPU / 'min_freq')) == requested:
        write(GPU / 'min_freq', original)
    STATE.unlink()


class InteractionBoost:
    def __init__(self):
        self.opps = sorted(int(v) for v in read(GPU / 'available_frequencies').split())
        self.pulses = sorted(CPU.glob('policy*/interactive/boostpulse'))
        if read(GPU / 'governor') != 'mali_ondemand' or not self.pulses:
            raise RuntimeError('expected Huawei Mali and interactive CPU frequency governors')
        if read(GPU_COOLING / 'type') != 'thermal-devfreq-0':
            raise RuntimeError('expected the Huawei GPU thermal cooling device')
        self.deadline = 0.0
        self.last_pulse = -CPU_PULSE_INTERVAL

    def permitted(self):
        return read(DPMS) == 'On' and int(read(GPU_COOLING / 'cur_state')) == 0

    def activate(self, now):
        if not self.permitted():
            self.release()
            return
        if not self.deadline:
            original = int(read(GPU / 'min_freq'))
            cap = int(read(GPU / 'max_freq')) or self.opps[-1]
            requested = max((frequency for frequency in self.opps if frequency <= cap), default=0)
            if requested > original:
                # Record ownership before changing sysfs so systemd can recover
                # the temporary floor if the listener is killed mid-gesture.
                temporary = STATE.with_suffix('.new')
                write(temporary, f'{original} {requested}')
                temporary.replace(STATE)
                write(GPU / 'min_freq', requested)
        self.deadline = now + GPU_TAIL
        if now - self.last_pulse >= CPU_PULSE_INTERVAL:
            for pulse in self.pulses:
                write(pulse, 1)
            self.last_pulse = now

    def release(self):
        reset_floor()
        self.deadline = 0.0

    def timeout(self, now):
        if self.deadline and (now >= self.deadline or not self.permitted()):
            self.release()
        return min(self.deadline - now, GUARD_INTERVAL) if self.deadline else None


def run():
    reset_floor()
    boost = InteractionBoost()
    touch = TouchActivity()
    fd = open_touch()
    wake_read, wake_write = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    signal.set_wakeup_fd(wake_write)
    signal.signal(signal.SIGTERM, lambda *_: None)
    signal.signal(signal.SIGINT, lambda *_: None)
    try:
        print('Listening for interaction on the built-in Huawei touchscreen', flush=True)
        while True:
            ready, _, _ = select.select((fd, wake_read), (), (), boost.timeout(time.monotonic()))
            if wake_read in ready:
                return
            if fd in ready:
                data = os.read(fd, EVENT.size * 64)
                if not data:
                    raise OSError('touchscreen input closed')
                for _, _, kind, code, value in EVENT.iter_unpack(data):
                    if touch.event(kind, code, value):
                        boost.activate(time.monotonic())
    finally:
        signal.set_wakeup_fd(-1)
        for descriptor in (fd, wake_read, wake_write):
            os.close(descriptor)
        boost.release()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reset', action='store_true', help='restore a floor owned by the listener')
    if parser.parse_args().reset:
        reset_floor()
    else:
        run()
