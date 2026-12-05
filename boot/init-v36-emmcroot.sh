#!/bin/busybox sh

PATH=/bin
export PATH

/bin/mount -t proc proc /proc 2>/dev/null || true
/bin/mount -t sysfs sysfs /sys 2>/dev/null || true
/bin/mount -t devtmpfs devtmpfs /dev 2>/dev/null || true
/bin/mkdir -p /run /sys/kernel/config /dev/pts /newroot
/bin/mount -t tmpfs -o mode=0755 tmpfs /run 2>/dev/null || true
/bin/mount -t devpts devpts /dev/pts 2>/dev/null || true
if [ -d /sys/kernel/config ]; then
    /bin/mount -t configfs configfs /sys/kernel/config 2>/dev/null || true
fi

log_v35() {
    message="$*"
    if [ -w /dev/kmsg ]; then /bin/busybox echo "<6>$message" > /dev/kmsg 2>/dev/null || true; fi
    if [ -w /dev/console ]; then /bin/busybox echo "$message" > /dev/console 2>/dev/null || true; fi
    /bin/busybox echo "$message" >> /run/v36-events.txt 2>/dev/null || true
}

log_v35 FRD_INIT_V36_STAGE_1
/bin/dmesg > /run/dmesg-before-gadget.txt 2>&1 || true

start_watchdog() {
    wd=''
    if [ -c /dev/watchdog0 ]; then wd=/dev/watchdog0; elif [ -c /dev/watchdog ]; then wd=/dev/watchdog; fi
    if [ -n "$wd" ] && /bin/busybox --list 2>/dev/null | /bin/busybox grep -qx watchdog; then
        /bin/busybox watchdog -F -t 3 "$wd" >/run/watchdog.log 2>&1 &
        /bin/sleep 1
        if /bin/busybox kill -0 $! 2>/dev/null; then log_v35 FRD_WATCHDOG_KEEPALIVE_RUNNING; return 0; fi
    fi
    if [ -x /bin/frd-watchdog-keepalive ]; then /bin/frd-watchdog-keepalive >/run/watchdog-helper.log 2>&1 & fi
    return 0
}

enable_huawei_wceis() {
    enabled=0
    for node in \
        /sys/class/android_usb/f_rndis/wceis \
        /sys/class/android_usb/android0/f_rndis/wceis \
        /sys/devices/virtual/android_usb/android0/f_rndis/wceis
    do
        if [ -w "$node" ]; then
            if /bin/busybox echo 1 > "$node" 2>/dev/null; then
                log_v35 "FRD_V35_WCEIS_ENABLED $node"
                enabled=1
            fi
        fi
    done
    if [ "$enabled" -eq 0 ]; then log_v35 FRD_V35_WCEIS_NODE_MISSING; fi
}

start_huawei_serial_shell() {
    serial_node="$1"
    serial_tag="${serial_node##*/}"
    (
        while true; do
            if [ -c "$serial_node" ]; then
                /bin/busybox echo "FRD V35 rescue root shell on $serial_tag" > "$serial_node" 2>/dev/null || true
                /bin/setsid /bin/sh -c "exec /bin/sh -i <'$serial_node' >'$serial_node' 2>&1" || true
            fi
            /bin/sleep 1
        done
    ) &
    log_v35 "FRD_V35_RESCUE_HUAWEI_SERIAL_WORKER $serial_tag"
}

start_acm_console() {
    serial_node=/dev/ttyGS0
    (
        TERM=vt100
        PATH=/bin:/sbin:/usr/bin:/usr/sbin
        export TERM PATH
        while true; do
            if [ -c "$serial_node" ]; then
                {
                    /bin/busybox echo '================================'
                    /bin/busybox echo 'FRD V36 initramfs rescue shell'
                    /bin/busybox echo 'Huawei Honor 8 / hi3650'
                    /bin/busybox echo '================================'
                    /bin/busybox id
                    /bin/uname -a
                } > "$serial_node" 2>/dev/null || true
                /bin/setsid /bin/busybox cttyhack /bin/sh -i < "$serial_node" > "$serial_node" 2>&1 || true
            fi
            /bin/sleep 1
        done
    ) &
    log_v35 FRD_V35_RESCUE_ACM_WORKER_READY
}

monitor_rndis() {
    last=''
    while true; do
        oper=$(/bin/cat /sys/class/net/rndis0/operstate 2>/dev/null || /bin/busybox echo missing)
        carrier=$(/bin/cat /sys/class/net/rndis0/carrier 2>/dev/null || /bin/busybox echo missing)
        state="operstate=$oper carrier=$carrier"
        if [ "$state" != "$last" ]; then log_v35 "FRD_RNDIS0_STATE $state"; last="$state"; fi
        /bin/busybox ifconfig rndis0 up >/dev/null 2>&1 || true
        /bin/sleep 2
    done
}

configure_gadget_v35() {
    gadget=/sys/kernel/config/usb_gadget/frd-v35
    config="$gadget/configs/c.1"
    rndis="$gadget/functions/rndis.gs4"
    acm="$gadget/functions/acm.GS0"
    if [ ! -d /sys/kernel/config/usb_gadget ]; then log_v35 FRD_V35_NO_CONFIGFS; return 1; fi

    /bin/mkdir -p "$gadget" || return 1
    /bin/busybox echo 0x12d1 > "$gadget/idVendor" 2>/dev/null || return 1
    /bin/busybox echo 0x107e > "$gadget/idProduct" 2>/dev/null || return 1
    /bin/busybox echo 0x0200 > "$gadget/bcdUSB" 2>/dev/null || true
    /bin/busybox echo 0x0100 > "$gadget/bcdDevice" 2>/dev/null || true
    /bin/busybox echo 0 > "$gadget/bDeviceClass" 2>/dev/null || true
    /bin/busybox echo 0 > "$gadget/bDeviceSubClass" 2>/dev/null || true
    /bin/busybox echo 0 > "$gadget/bDeviceProtocol" 2>/dev/null || true

    /bin/mkdir -p "$gadget/strings/0x409" "$config/strings/0x409"
    /bin/busybox echo FRD44V35DEV001 > "$gadget/strings/0x409/serialnumber" 2>/dev/null || true
    /bin/busybox echo 'FRD Linux bring-up' > "$gadget/strings/0x409/manufacturer" 2>/dev/null || true
    /bin/busybox echo 'FRD DEBIAN EMMC V36' > "$gadget/strings/0x409/product" 2>/dev/null || true
    /bin/busybox echo 'RNDIS Huawei serial and CDC ACM Debian root shell' > "$config/strings/0x409/configuration" 2>/dev/null || true
    /bin/busybox echo 120 > "$config/MaxPower" 2>/dev/null || true

    /bin/mkdir -p "$rndis" || return 1
    enable_huawei_wceis
    if [ -w "$gadget/os_desc/use" ]; then
        /bin/busybox echo 1 > "$gadget/os_desc/use" 2>/dev/null || true
        /bin/busybox echo 0xcd > "$gadget/os_desc/b_vendor_code" 2>/dev/null || true
        /bin/busybox echo MSFT100 > "$gadget/os_desc/qw_sign" 2>/dev/null || true
        if [ -w "$rndis/os_desc/interface.rndis/compatible_id" ]; then
            /bin/busybox echo RNDIS > "$rndis/os_desc/interface.rndis/compatible_id" 2>/dev/null || true
        fi
        if [ ! -e "$gadget/os_desc/c.1" ]; then /bin/ln -s "$config" "$gadget/os_desc/c.1" 2>/dev/null || true; fi
    fi

    /bin/mkdir -p "$gadget/functions/hw_acm.modem" || return 1
    /bin/mkdir -p "$gadget/functions/hw_acm.pcui" || return 1
    /bin/mkdir -p "$gadget/functions/hw_acm.diag" || return 1
    /bin/mkdir -p "$acm" || return 1

    /bin/ln -s "$rndis" "$config/f1" 2>/dev/null || return 1
    /bin/ln -s "$gadget/functions/hw_acm.modem" "$config/f2" 2>/dev/null || return 1
    /bin/ln -s "$gadget/functions/hw_acm.pcui" "$config/f3" 2>/dev/null || return 1
    /bin/ln -s "$gadget/functions/hw_acm.diag" "$config/f4" 2>/dev/null || return 1
    /bin/ln -s "$acm" "$config/f5" 2>/dev/null || return 1

    /bin/busybox mdev -s >/run/mdev-after-functions.log 2>&1 || true
    udc=$(/bin/busybox ls -1 /sys/class/udc 2>/dev/null | /bin/busybox head -n 1)
    if [ -z "$udc" ]; then log_v35 FRD_V35_NO_UDC; return 1; fi
    /bin/busybox echo "$udc" > "$gadget/UDC" 2>/dev/null || return 1
    log_v35 FRD_V35_UDC_BOUND

    /bin/busybox mdev -s >/run/mdev-after-bind.log 2>&1 || true
    wait_count=0
    while [ ! -c /dev/ttyGS0 ] && [ "$wait_count" -lt 10 ]; do
        /bin/sleep 1
        /bin/busybox mdev -s >/dev/null 2>&1 || true
        wait_count=$((wait_count + 1))
    done
    if [ -c /dev/ttyGS0 ]; then log_v35 FRD_V35_ACM_TTY_READY; else log_v35 FRD_V35_ACM_TTY_MISSING; fi

    wait_count=0
    while [ ! -d /sys/class/net/rndis0 ] && [ "$wait_count" -lt 30 ]; do
        /bin/sleep 1
        wait_count=$((wait_count + 1))
    done
    if [ -d /sys/class/net/rndis0 ] && /bin/frd-rndis-setup >/run/frd-rndis-setup.log 2>&1; then
        log_v35 FRD_RNDIS0_CONFIG_HELPER_OK
        log_v35 FRD_RNDIS0_IP_192.168.77.2
    else
        log_v35 FRD_V35_RNDIS_SETUP_FAILED
    fi
    return 0
}

start_rescue_services() {
    /bin/busybox mdev -s >/dev/null 2>&1 || true
    for serial_node in /dev/ttyHwGS0 /dev/ttyHwGS1 /dev/ttyHwGS2; do
        if [ -c "$serial_node" ]; then start_huawei_serial_shell "$serial_node"; fi
    done
    start_acm_console
    if [ -x /bin/frd-shell-server ]; then /bin/frd-shell-server >/run/frd-shell-server.log 2>&1 & fi
    monitor_rndis &
    log_v35 FRD_INIT_V35_RESCUE_STABLE_LOOP
    while true; do /bin/sleep 3600; done
}

read_ext4_label() {
    candidate="$1"
    /bin/busybox dd if="$candidate" bs=1 skip=1144 count=16 2>/dev/null |
        /bin/busybox tr -d '\000'
}

validate_internal_parent() {
    candidate="$1"
    case "$candidate" in /dev/mmcblk0p*) ;; *) return 1 ;; esac
    [ "$(/bin/cat /sys/class/block/mmcblk0/device/type 2>/dev/null)" = MMC ] || return 1
    return 0
}

validate_external_parent() {
    candidate="$1"
    case "$candidate" in /dev/mmcblk1p*) ;; *) return 1 ;; esac
    [ "$(/bin/cat /sys/class/block/mmcblk1/device/type 2>/dev/null)" = SD ] || return 1
    sd_host=$(/bin/busybox readlink -f /sys/class/block/mmcblk1/device 2>/dev/null)
    case "$sd_host" in *hi_mci.1/mmc_host/mmc1/*) ;; *) return 1 ;; esac
    return 0
}

try_root_candidate() {
    candidate="$1"
    expected_label="$2"
    expected_location="$3"
    [ -b "$candidate" ] || return 1
    [ "$(read_ext4_label "$candidate")" = "$expected_label" ] || return 1
    if ! /bin/mount -t ext4 -o rw "$candidate" /newroot; then return 1; fi
    if [ ! -s /newroot/etc/debian_version ] ||
       [ ! -x /newroot/sbin/init-frd ] ||
       [ ! -x /newroot/bin/bash ]; then
        /bin/umount /newroot 2>/dev/null || true
        return 1
    fi
    if [ "$expected_location" = EMMC ]; then
        if ! /bin/busybox grep -qx 'FRD_ROOT=EMMC' /newroot/etc/frd-root-location 2>/dev/null ||
           ! /bin/busybox grep -qx 'LABEL=FRDROOT' /newroot/etc/frd-root-location 2>/dev/null; then
            /bin/umount /newroot 2>/dev/null || true
            return 1
        fi
    fi
    selected_root="$candidate"
    selected_location="$expected_location"
    return 0
}

rollback_moved_mounts() {
    /bin/mount --move /newroot/run /run 2>/dev/null || true
    /bin/mount --move /newroot/dev /dev 2>/dev/null || true
    /bin/mount --move /newroot/sys /sys 2>/dev/null || true
    /bin/mount --move /newroot/proc /proc 2>/dev/null || true
}

start_watchdog
if [ -x /bin/frd-fb-marker ]; then /bin/frd-fb-marker >/run/fb-marker.log 2>&1 & fi
if ! configure_gadget_v35; then
    log_v35 FRD_V35_GADGET_CONFIGURATION_FAILED
    start_rescue_services
fi

root_wait=0
while [ ! -b /dev/mmcblk0 ] && [ "$root_wait" -lt 30 ]; do
    /bin/sleep 1
    /bin/busybox mdev -s >/dev/null 2>&1 || true
    root_wait=$((root_wait + 1))
done

selected_root=''
selected_location=''
for candidate in /dev/mmcblk0p*; do
    [ -b "$candidate" ] || continue
    validate_internal_parent "$candidate" || continue
    if try_root_candidate "$candidate" FRDROOT EMMC; then break; fi
done

if [ -z "$selected_root" ]; then
    log_v35 FRD_V36_EMMC_ROOT_NOT_FOUND
    for candidate in /dev/mmcblk1p*; do
        [ -b "$candidate" ] || continue
        validate_external_parent "$candidate" || continue
        if try_root_candidate "$candidate" FRDROOT_OLD SD_FALLBACK; then break; fi
    done
fi

if [ -z "$selected_root" ]; then
    log_v35 FRD_V36_NO_VALID_ROOT_RESCUE
    start_rescue_services
fi
log_v35 "FRD_V36_ROOT_SELECTED $selected_location $selected_root"
log_v35 "FRD_V36_DEBIAN_ROOTFS_READY $(/bin/cat /newroot/etc/debian_version 2>/dev/null)"

/bin/mkdir -p /newroot/proc /newroot/sys /newroot/dev /newroot/run
if ! /bin/mount --move /proc /newroot/proc; then log_v35 FRD_V35_MOVE_PROC_FAILED; start_rescue_services; fi
if ! /bin/mount --move /sys /newroot/sys; then rollback_moved_mounts; log_v35 FRD_V35_MOVE_SYS_FAILED; start_rescue_services; fi
if ! /bin/mount --move /dev /newroot/dev; then rollback_moved_mounts; log_v35 FRD_V35_MOVE_DEV_FAILED; start_rescue_services; fi
if ! /bin/mount --move /run /newroot/run; then rollback_moved_mounts; log_v35 FRD_V35_MOVE_RUN_FAILED; start_rescue_services; fi

log_v35 FRD_V36_SWITCH_ROOT_EXEC
exec /bin/busybox switch_root /newroot /sbin/init-frd

rollback_moved_mounts
log_v35 FRD_V36_SWITCH_ROOT_RETURNED
start_rescue_services
