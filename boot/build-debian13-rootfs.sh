#!/usr/bin/env bash
# Build a clean, deterministic Debian 13 (trixie) arm64 minbase rootfs for Huawei Honor 8 (FRD).
# Run on an x86_64 or arm64 Linux host as root with:
#   apt-get install -y debootstrap qemu-user-static proot debian-archive-keyring xz-utils
#
# Usage:
#   sudo ./build-debian13-rootfs.sh [OUTPUT_DIR]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK_ROOT="${1:-$PWD/work-debian13-rootfs}"
ROOTFS="$WORK_ROOT/rootfs"
ARCHIVE="$WORK_ROOT/debian13-trixie-arm64-frd-rootfs.tar.xz"
LOG="$WORK_ROOT/debootstrap.log"
MIRROR="${DEBIAN_MIRROR:-https://deb.debian.org/debian}"

PACKAGES_CSV="bash,coreutils,util-linux,mount,procps,iproute2,iputils-ping,netbase,ca-certificates,kmod,e2fsprogs,vim-tiny,less,findutils,grep,sed,tar,gzip,xz-utils,hostname"

for tool in debootstrap qemu-aarch64-static proot tar xz sha256sum; do
    command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done
[[ "$(id -u)" -eq 0 ]] || { echo "Please run as root (sudo)." >&2; exit 1; }

if [[ -e "$ARCHIVE" ]]; then
    echo "Refusing to overwrite existing archive: $ARCHIVE" >&2
    exit 1
fi
if [[ -d "$ROOTFS" ]] && [[ -n "$(find "$ROOTFS" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    echo "Refusing to reuse non-empty rootfs directory: $ROOTFS" >&2
    exit 1
fi

mkdir -p "$ROOTFS"

echo "[1/4] Running debootstrap foreign stage (Debian 13 trixie arm64)..."
debootstrap \
    --foreign \
    --arch=arm64 \
    --variant=minbase \
    --include="$PACKAGES_CSV" \
    --keyring=/usr/share/keyrings/debian-archive-keyring.gpg \
    trixie "$ROOTFS" "$MIRROR" \
    /usr/share/debootstrap/scripts/trixie > "$LOG" 2>&1

echo "[2/4] Completing second stage inside qemu-aarch64-static..."
proot -0 -q /usr/bin/qemu-aarch64-static -r "$ROOTFS" -w / \
    /bin/sh /debootstrap/debootstrap --second-stage >> "$LOG" 2>&1

echo "[3/4] Installing Honor 8 base configs and /sbin/init-frd..."
install -m 0644 "$SCRIPT_DIR/sources.list" "$ROOTFS/etc/apt/sources.list"
install -m 0755 "$SCRIPT_DIR/init-frd" "$ROOTFS/sbin/init-frd"

printf '%s\n' frd-linux > "$ROOTFS/etc/hostname"
cat > "$ROOTFS/etc/hosts" <<'EOF'
127.0.0.1 localhost
127.0.1.1 frd-linux
::1 localhost ip6-localhost ip6-loopback
EOF
printf '%s\n' 'nameserver 1.1.1.1' > "$ROOTFS/etc/resolv.conf"
cat > "$ROOTFS/etc/fstab" <<'EOF'
# Root is mounted by the FRD initramfs; add /home or extra mounts after first boot.
EOF

mkdir -p "$ROOTFS/lib/firmware" "$ROOTFS/run" "$ROOTFS/proc" "$ROOTFS/sys" "$ROOTFS/dev" "$ROOTFS/root"
chmod 0700 "$ROOTFS/root"

# Keep root password locked on initial image; access first boot via USB ACM console (/dev/ttyGS0).
sed -i 's/^root:[^:]*:/root:!:/' "$ROOTFS/etc/shadow"

proot -0 -q /usr/bin/qemu-aarch64-static -r "$ROOTFS" -w / /bin/bash -c '
set -e
export DEBIAN_FRONTEND=noninteractive
dpkg --configure -a
apt-get update
apt-get install -y --no-install-recommends bash coreutils util-linux mount procps iproute2 iputils-ping netbase ca-certificates kmod e2fsprogs vim-tiny less findutils grep sed tar gzip xz-utils hostname
apt-get clean
rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*
'

echo "[4/4] Packing deterministic tarball -> $ARCHIVE"
SOURCE_DATE_EPOCH="$(date -u +%s)"
tar \
    --sort=name \
    --numeric-owner \
    --mtime="@$SOURCE_DATE_EPOCH" \
    --clamp-mtime \
    --pax-option=delete=atime,delete=ctime \
    -C "$ROOTFS" -cJf "$ARCHIVE" .

sha256sum "$ARCHIVE" | tee "$WORK_ROOT/SHA256SUMS.txt"
echo "Done: $ARCHIVE"
