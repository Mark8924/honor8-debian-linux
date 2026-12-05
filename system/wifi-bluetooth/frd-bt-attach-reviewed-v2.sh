#!/bin/sh
# Verified FRD BCM4345C0 cold-init path. No BDADDR/NV operations.
set -eu
test "$(id -u)" = 0
power_id=
for entry in /sys/class/rfkill/rfkill*; do
    test -r "$entry/type" || continue
    if [ "$(cat "$entry/type")" = bluetooth ] && [ "$(cat "$entry/name")" = bt_power ]; then
        test -z "$power_id" || { echo AMBIGUOUS_BT_POWER; exit 1; }
        power_id=${entry##*rfkill}
    fi
done
if [ "${1:-start}" = power-off ]; then
    test -z "$power_id" || /usr/sbin/rfkill block "$power_id"
    exit 0
fi
test "${1:-start}" = start
/usr/local/sbin/frd-wifi-up --check >/dev/null
test -n "$power_id"
test -c /dev/ttyAMA4
test -L /sys/bus/platform/devices/bluetooth_power/driver
test -L /sys/bus/platform/devices/bluetooth_sleep/driver
firmware=BCM4345C0_003.001.025.0161.0000.hcd
cmp -s "/lib/firmware/brcm/$firmware" "/var/lib/frd-p4/private/firmware/$firmware"
# The cold power cycle also clears BlueZ's prior runtime local-name setting.
/usr/sbin/rfkill block "$power_id"
/usr/sbin/rfkill unblock "$power_id"
exec /usr/bin/stdbuf -oL -eL /usr/bin/hciattach -n -t 20 -s 115200 /dev/ttyAMA4 bcm43xx 115200 flow nosleep
