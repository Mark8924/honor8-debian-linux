#!/usr/bin/python3
"""Show a one-second system snapshot on the Honor 8."""

import os
from pathlib import Path
import time


PROC = Path('/proc')
SYS = Path('/sys')
BATTERY = SYS / 'class/power_supply/Battery'
CHARGER = SYS / 'class/hw_power/charger/charge_data'
GPU = SYS / 'class/devfreq/gpufreq'
UNAVAILABLE = 'n/a'


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def number(path):
    value = read(path)
    return int(value) if value.lstrip('-').isdigit() else None


def scale(value, divisor, unit, decimals=0):
    return f'{value / divisor:.{decimals}f}{unit}' if value is not None else UNAVAILABLE


def cpu_times():
    line = read(PROC / 'stat').splitlines()[0]
    times = [int(field) for field in line.split()[1:9]]
    return sum(times), times[3] + times[4]


def default_interface():
    routes = [line.split() for line in read(PROC / 'net/route').splitlines()[1:]]
    defaults = [route for route in routes if route[1] == route[7] == '00000000'
                and int(route[3], 16) & 1]
    return min(defaults, key=lambda route: int(route[6]))[0] if defaults else None


def root_disk():
    device = os.stat('/').st_dev
    path = (SYS / f'dev/block/{os.major(device)}:{os.minor(device)}').resolve()
    if (path / 'partition').exists():
        path = path.parent
    return path if (path / 'stat').exists() else None


def io_counters(disk, interface):
    disk_stats = read(disk / 'stat').split() if disk is not None else []
    disk_bytes = [int(disk_stats[index]) * 512 if len(disk_stats) > index else None
                  for index in (2, 6)]
    net_bytes = [number(SYS / 'class/net' / interface / 'statistics' / counter)
                 if interface else None for counter in ('rx_bytes', 'tx_bytes')]
    return (*disk_bytes, *net_bytes)


def rate(before, after, elapsed):
    if before is None or after is None or after < before:
        return UNAVAILABLE
    per_second = (after - before) / elapsed
    return (scale(per_second, 1024**2, ' MiB/s', 1) if per_second >= 1024**2
            else scale(per_second, 1024, ' KiB/s', 1))


def memory_usage(total, free):
    if not total:
        return 'disabled'
    used = total - free
    return f'{100 * used / total:.0f}%  {used / 1024**2:.1f}/{total / 1024**2:.1f} GiB'


def main():
    interface = default_interface()
    disk = root_disk()
    start = time.monotonic()
    cpu_before, idle_before = cpu_times()
    io_before = io_counters(disk, interface)
    time.sleep(1)
    cpu_after, idle_after = cpu_times()
    io_after = io_counters(disk, interface)
    elapsed = time.monotonic() - start
    disk_read, disk_write, net_rx, net_tx = (
        rate(before, after, elapsed) for before, after in zip(io_before, io_after)
    )

    power = ', '.join(name for name in ('Mains', 'USB')
                      if number(SYS / 'class/power_supply' / name / 'online') == 1)
    percent = number(BATTERY / 'capacity')
    status = read(BATTERY / 'status') or UNAVAILABLE
    current = number(BATTERY / 'current_now')
    current_text = f'{current / 1000:+.0f} mA' if current is not None else UNAVAILABLE
    limit = number(CHARGER / 'charge_control_end_threshold')
    limit_text = 'off' if limit == 0 else scale(limit, 1, '%')
    print(f'Battery  {scale(percent, 1, "%")}  {status}  {current_text}  '
          f'{scale(number(BATTERY / "temp"), 10, " °C", 1)}'
          f'  |  power: {power or "battery"}  |  limit: {limit_text}')

    policies = sorted((SYS / 'devices/system/cpu/cpufreq').glob('policy*'))
    frequencies = ' / '.join(scale(number(policy / 'scaling_cur_freq'), 1000, ' MHz')
                             for policy in policies)
    cpu_delta = cpu_after - cpu_before
    idle_delta = min(cpu_delta, max(0, idle_after - idle_before))
    busy = scale(100 * (cpu_delta - idle_delta) / cpu_delta, 1, '%') if cpu_delta > 0 else UNAVAILABLE
    print(f'CPU      {busy} busy  |  clusters: {frequencies or UNAVAILABLE}')
    gpu_busy = scale(number(GPU / 'mali_ondemand/utilisation'), 1, '%')
    gpu_freq = scale(number(GPU / 'cur_freq'), 10**6, ' MHz')
    print(f'GPU      Mali-T880  {gpu_busy} busy  |  {gpu_freq}')

    mem = {fields[0].rstrip(':'): int(fields[1])
           for line in read(PROC / 'meminfo').splitlines() if (fields := line.split())}
    print(f'Memory   {memory_usage(mem["MemTotal"], mem["MemAvailable"])}'
          f'  |  swap: {memory_usage(mem["SwapTotal"], mem["SwapFree"])}')

    fs = os.statvfs('/')
    used = (fs.f_blocks - fs.f_bfree) * fs.f_frsize
    available = fs.f_bavail * fs.f_frsize
    used_percent = f'{100 * used / (used + available):.0f}%' if used + available else UNAVAILABLE
    print(f'Disk     / {used_percent} used  |  {scale(available, 1024**3, " GiB", 1)} free'
          f'  |  {disk.name if disk else "/"}: read {disk_read}, write {disk_write}')
    print(f'Network  {interface or UNAVAILABLE}  |  down {net_rx}, up {net_tx}')

    zones = {}
    for zone in (SYS / 'class/thermal').glob('thermal_zone*'):
        name = read(zone / 'type')
        if name in ('soc_thermal', 'gpu'):
            zones[name] = number(zone / 'temp')
    soc_temp = scale(zones.get('soc_thermal'), 1000, ' °C', 1)
    gpu_temp = scale(zones.get('gpu'), 1000, ' °C', 1)
    load = ' '.join(f'{value:.2f}' for value in os.getloadavg())
    print(f'System   SoC {soc_temp}  |  GPU {gpu_temp}  |  load avg {load}')


if __name__ == '__main__':
    main()
