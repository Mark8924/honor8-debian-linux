#!/usr/bin/env python3
"""Universal EMUI 8 (Huawei Honor 8 / Hi3650) KERNEL / RAMDISK / RECOVERY_RAMDISK repacker.

Replaces only the gzipped kernel (`Image-fit.gz` / `Image.gz`) or initramfs (`*.cpio.gz`)
payload inside a user's own backed-up stock EMUI 8 Android Boot Image v0 container while:
  - Preserving exact partition size (24 MiB KERNEL / 16 MiB RAMDISK / 32 MiB RECOVERY_RAMDISK)
  - Preserving Huawei EMUI 8 load addresses, kernel cmdline, and trailing AVB0/AVBf footer
  - Updating only the payload size field and legacy 20-byte SHA-1 boot ID in the header
  - Refusing to overwrite if the new payload would collide with the trailing AVB metadata

Usage:
  # Repack KERNEL partition image (24 MiB)
  python3 repack_emui8_image.py kernel --stock stock-KERNEL.img --payload Image-fit.gz --out kernel-linux.img

  # Repack normal RAMDISK partition image (16 MiB)
  python3 repack_emui8_image.py ramdisk --stock stock-RAMDISK.img --payload initramfs-frd-v36-emmcroot.cpio.gz --out ramdisk-linux.img

  # Repack RECOVERY_RAMDISK partition image (32 MiB)
  python3 repack_emui8_image.py ramdisk --stock stock-RECOVERY_RAMDISK.img --payload initramfs-frd-v36-emmcroot.cpio.gz --out recovery_ramdisk-linux.img
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import struct
import sys


def align_up(value: int, page_size: int) -> int:
    return ((value + page_size - 1) // page_size) * page_size


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_bootimg_v0(data: bytes) -> dict:
    if len(data) < 2048 or data[:8] != b"ANDROID!":
        raise ValueError("Input stock image does not start with ANDROID! boot image magic")
    fields = struct.unpack_from("<10I", data, 8)
    kernel_size, kernel_addr, ramdisk_size, ramdisk_addr, second_size, second_addr, tags_addr, page_size, header_version, _ = fields
    if page_size not in (2048, 4096):
        raise ValueError(f"Unexpected page_size={page_size} in stock image")
    if header_version != 0:
        raise ValueError(f"Expected EMUI 8 header_version=0, got {header_version}")

    avb_offset = None
    if len(data) >= 64 and data[-64:-60] == b"AVBf":
        _, _, _, orig_img_size, vbmeta_offset, vbmeta_size, _ = struct.unpack(">4sIIQQQ28s", data[-64:])
        if data[vbmeta_offset:vbmeta_offset + 4] == b"AVB0":
            avb_offset = vbmeta_offset

    return {
        "kernel_size": kernel_size,
        "kernel_addr": kernel_addr,
        "ramdisk_size": ramdisk_size,
        "ramdisk_addr": ramdisk_addr,
        "second_size": second_size,
        "second_addr": second_addr,
        "tags_addr": tags_addr,
        "page_size": page_size,
        "avb_offset": avb_offset,
    }


def compute_legacy_boot_id(kernel: bytes, ramdisk: bytes, second: bytes) -> bytes:
    h = hashlib.sha1()
    h.update(kernel)
    h.update(struct.pack("<I", len(kernel)))
    h.update(ramdisk)
    h.update(struct.pack("<I", len(ramdisk)))
    h.update(second)
    h.update(struct.pack("<I", len(second)))
    return h.digest()


def repack(kind: str, stock: bytes, payload: bytes) -> tuple[bytes, dict]:
    info = parse_bootimg_v0(stock)
    page = info["page_size"]
    limit = info["avb_offset"] if info["avb_offset"] is not None else len(stock)

    if kind == "kernel":
        if info["ramdisk_size"] != 0 or info["second_size"] != 0:
            raise ValueError("Stock KERNEL image is expected to be a split EMUI 8 kernel-only container (ramdisk_size=0)")
        if not payload.startswith(b"\x1f\x8b"):
            raise ValueError("Kernel payload must be a gzip-compressed ARM64 Image (Image.gz / Image-fit.gz)")
        new_end = align_up(page + len(payload), page)
        if new_end > limit:
            raise ValueError(
                f"Kernel payload ({len(payload)} B, aligned end {new_end}) exceeds container limit ({limit} B). "
                "Recompress with gzip -9 or strip unused debug symbols."
            )
        out = bytearray(stock)
        out[page:limit] = bytes(limit - page)
        out[page:page + len(payload)] = payload
        struct.pack_into("<I", out, 8, len(payload))
        out[576:596] = compute_legacy_boot_id(payload, b"", b"")
    elif kind == "ramdisk":
        if info["kernel_size"] != 0 or info["second_size"] != 0:
            raise ValueError("Stock RAMDISK / RECOVERY_RAMDISK image is expected to be a split EMUI 8 ramdisk-only container (kernel_size=0)")
        if not payload.startswith(b"\x1f\x8b"):
            raise ValueError("Ramdisk payload must be a gzip-compressed cpio archive (*.cpio.gz)")
        new_end = align_up(page + len(payload), page)
        if new_end > limit:
            raise ValueError(
                f"Ramdisk payload ({len(payload)} B, aligned end {new_end}) exceeds container limit ({limit} B)"
            )
        out = bytearray(stock)
        out[page:limit] = bytes(limit - page)
        out[page:page + len(payload)] = payload
        struct.pack_into("<I", out, 16, len(payload))
        out[576:596] = compute_legacy_boot_id(b"", payload, b"")
    else:
        raise ValueError(f"Unsupported kind: {kind}")

    meta = {
        "kind": kind,
        "output_bytes": len(out),
        "payload_bytes": len(payload),
        "page_size": page,
        "avb_offset": info["avb_offset"],
        "headroom_bytes": limit - new_end,
        "output_sha256": sha256_hex(bytes(out)),
    }
    return bytes(out), meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Repack Honor 8 EMUI 8 KERNEL / RAMDISK / RECOVERY_RAMDISK images")
    parser.add_argument("kind", choices=("kernel", "ramdisk"), help="Partition image kind")
    parser.add_argument("--stock", type=Path, required=True, help="Path to your backed-up stock EMUI 8 partition image")
    parser.add_argument("--payload", type=Path, required=True, help="Path to Image-fit.gz (kernel) or initramfs*.cpio.gz (ramdisk)")
    parser.add_argument("--out", type=Path, required=True, help="Output flashable image path")
    args = parser.parse_args()

    stock_bytes = args.stock.read_bytes()
    payload_bytes = args.payload.read_bytes()
    result, meta = repack(args.kind, stock_bytes, payload_bytes)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(result)

    print(f"Repacked {meta['kind']} image -> {args.out}")
    print(f"  Total size   : {meta['output_bytes']:,} bytes")
    print(f"  Payload size : {meta['payload_bytes']:,} bytes (headroom: {meta['headroom_bytes']:,} bytes)")
    print(f"  AVB metadata : {'preserved @ ' + str(meta['avb_offset']) if meta['avb_offset'] else 'none'}")
    print(f"  SHA-256      : {meta['output_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
