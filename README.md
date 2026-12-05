# Honor 8 (FRD-AL00 / Kirin 950) — Native Debian 13 Linux

[![Device](https://img.shields.io/badge/Device-Huawei%20Honor%208%20(FRD--AL00)-009688)](#hardware-status)
[![SoC](https://img.shields.io/badge/SoC-Kirin%20950%20(4xA72%20%2B%204xA53)-2563eb)](#hardware-status)
[![OS](https://img.shields.io/badge/OS-Debian%2013%20(Trixie)%20arm64-a81d33)](#architecture)
[![Kernel](https://img.shields.io/badge/Kernel-4.4.23--frd24-f59e0b)](kernel/)
[![License](https://img.shields.io/badge/License-MIT%20%2F%20GPL--2.0-10b981)](LICENSE)

> **中文文档 / Full Chinese Flashing Tutorial**: See **[README_CN.md](README_CN.md)** and the step-by-step guides in **[docs/](docs/)**.

Turn a 2016 **Huawei Honor 8 (`FRD-AL00` / HiSilicon Kirin 950 / Mali-T880 MP4)** into a fully functional, **native Debian 13 (Trixie) arm64** Linux pocket workstation and ultra-low-power 24/7 home server (~**1.18 W** idle in headless mode) — with **zero Android container, zero Halium, and zero libhybris**!

---

## Highlights

- **Native Normal Boot on EMUI 8**: Boots straight into Debian 13 from internal eMMC (`FRDROOT`, ext4) with `systemd` PID 1 and Huawei BFMR boot-completion handshake (eliminates the stock 600-second eRecovery panic).
- **Zero-libhybris Native GPU Acceleration**: Custom `frd_dss.ko` DRM/KMS + DMA-BUF/PRIME bridge with hardware TE frame pacing + **Mesa 25.0.7 native Panfrost UK10.6** backend (EGL 1.5 / OpenGL ES 3.1) driving **GNOME 48 Wayland** (GTK4, Qt6, Xwayland/GLX, touch, Chinese IBus OSK).
- **Native Speaker Audio**: Standard ALSA + **PipeWire 1.4.2** + WirePlumber playback over the direct S1 speaker path with physical idle PA shutdown and full 0–100% volume persistence.
- **24/7 Server Hardening**:
  - **Hardware Battery Charge Limit**: Kernel-level BQ25892 threshold control (`50%–99%`, 10% hysteresis — e.g., stop at 70%, resume at 60%) via CLI, GNOME Settings, or Web UI.
  - **4 GiB LZ4 ZRAM + 1.8 GiB `mem_limit`**: Prevents OOM on 3.6 GiB physical RAM without wearing out the 2016 eMMC flash.
  - **One-Click Headless Power-Save Mode**: Stops GNOME/audio daemons on demand — drops whole-phone draw from **2.15 W → 1.18 W**, CPU to **0.4% (480 MHz)**, RAM to **22% (2.86 GiB free)**, and SoC to **~33.5 °C**.
- **Honor 8 Command Deck (`panel/`)**: Real-time web monitoring & hardware control dashboard (SSE telemetry, interactive `xterm.js` WebSocket root Zsh PTY, 12-zone thermal heatmap, multi-day battery/outage graph, LED/torch/vibrator/backlight controls) + dual-route **LAN-first / Public SSH Relay** auto-failover + native companion **Android APK** source.

---

## Hardware Status

| Subsystem | Status | Implementation Notes |
| --- | --- | --- |
| **Boot (Normal & Recovery)** | Working | EMUI 8 `KERNEL` + `RAMDISK` + `RECOVERY_RAMDISK` + BFMR ACK |
| **Internal eMMC + microSD** | Working | eMMC `FRDROOT` (`/`), microSD (`/home`), USB OTG storage |
| **Display (1080×1920 DSI)** | Working | Native DRM/KMS (`frd_dss.ko`) + hardware TE pacing + backlight |
| **GPU (Mali-T880 MP4)** | Working | Native Mesa 25 Panfrost UK10.6 (EGL 1.5 / GLES 3.1, DMA-BUF) |
| **Desktop (GNOME 48)** | Working | Wayland + Xwayland, 2× HiDPI, touch, Chinese IBus OSK |
| **Touchscreen (Synaptics)** | Working | Direct multitouch + `frd-touch-boost` CPU/GPU boost daemon |
| **Power Key & Sleep/Wake** | Working | `frd-power-key-display` with automatic dark-panel DPMS recovery |
| **Wi-Fi (BCM43455)** | Working | Signed `dev_wifi.ko` + `bcmdhd.ko` + NetworkManager (user-extracted firmware) |
| **Bluetooth (BCM4345C0)** | Working | `hciattach` over `/dev/ttyAMA4` + BlueZ (user-extracted `.hcd`) |
| **Onboard Speaker Audio** | Working | Kernel S1 bridge + PipeWire 1.4.2 + WirePlumber + RTKit |
| **Battery / Charger / Thermals** | Working | Full sysfs telemetry, 12 thermal zones, hardware charge limit (50–99%) |
| **RGB LED / Torch / Vibrator** | Working | Standard sysfs (`/sys/class/leds`, `/sys/class/timed_output/vibrator`) |
| **USB Gadget (ACM + RNDIS)** | Working | Initramfs rescue console (`/dev/ttyGS0` + `192.168.77.2`) |
| **USB OTG Host (Dock / Flash Drive)** | Partial | USB flash drives work; intermittent disconnect under heavy dock hubs |
| **Mic / 3.5mm Jack / BT Audio** | Untested / WIP | Default route targets onboard speaker only |
| **Cellular Modem / Camera / Fingerprint** | Not Implemented | No RIL/ModemManager, ISP camera, or fingerprint stack |

---

## Architecture

```text
EMUI 8 Bootloader (Unlocked)
 ├── KERNEL (24 MiB)            -> Linux 4.4.23-frd24 (Image-fit.gz)
 ├── RAMDISK (16 MiB)           -> initramfs-frd-v36 (USB ACM/RNDIS rescue -> switch_root FRDROOT)
 ├── RECOVERY_RAMDISK (32 MiB)  -> initramfs-frd-v36 (Fallback rescue & flashing environment)
 └── eMMC p61 (ext4 FRDROOT)    -> Debian 13 (Trixie) arm64 + systemd PID 1
      ├── BFMR Boot-Ready       -> /dev/hw_bfm ioctl(0x40044207, 0x7fffffff)
      ├── Hardware Services     -> Wi-Fi, BT, Charge Limit, 4G LZ4 ZRAM, Touch Boost, Power Key
      ├── Desktop Stack (Opt.)  -> Native Mesa 25 Panfrost -> GNOME 48 Wayland + PipeWire Audio
      └── Command Deck Panel    -> Pure Python :8899 (Web UI + xterm.js PTY + Dual-Route Relay)
```

---

## Repository Layout

| Path | Contents |
| --- | --- |
| [`docs/`](docs/) | Complete step-by-step Chinese flashing, normal-boot, desktop, panel & recovery guides |
| [`kernel/`](kernel/) | Production `4.4.23-frd24` `.config`, checksums, and core kernel patches |
| [`boot/`](boot/) | `initramfs` v36 `/init`, universal EMUI 8 image repacker (`repack_emui8_image.py`), Debian 13 rootfs builder, BFMR handshake |
| [`system/`](system/) | Charge-limit CLI/Polkit/GNOME patch, Wi-Fi/BT loaders, power-key/touch-boost daemons, 4G ZRAM, `frd-hwstat`, generic SSH relay |
| [`graphics/`](graphics/) | Native Mesa 25 Panfrost UK10.6, Mutter/Cogl GPU OOM guard, Clutter 48.7 typelib fix, GNOME 48 phone UI & OSK patches |
| [`audio/`](audio/) | Native speaker ALSA/PipeWire controller, PipeWire 1.4.2 SPA volume-props fix, RTKit config |
| [`panel/`](panel/) | Real-time Web telemetry/control dashboard, macOS dual-route proxy/CLI, companion Android APK source |

---

## Prebuilt Releases

Download prebuilt kernel images, signed modules, initramfs, base Debian 13 rootfs, and precompiled Mesa 25 / Mutter 48 / PipeWire ARM64 packages from **[GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases)**.

> **Important Firmware Notice**: This repository and its releases do **not** redistribute proprietary Huawei firmware blobs (`fw_bcm43455_hw.bin`, `nvram_*.txt`, `BCM4345C0_*.hcd`) or stock EMUI partitions (`nvme`, `oeminfo`, `vendor`). Follow [`docs/01-prerequisites-and-unlock.md`](docs/01-prerequisites-and-unlock.md) to back up and extract them directly from your own Honor 8.

---

## Step-by-Step Documentation (中文完整教程)

1. **[01 · 准备工作、EMUI 8 基线与强制备份](docs/01-prerequisites-and-unlock.md)** — Prerequisites, bootloader unlock, mandatory `nvme`/`oeminfo` backup, extracting Wi-Fi/BT firmware.
2. **[02 · 分区改造与刷入 Debian 13](docs/02-flashing-debian13.md)** — Creating `FRDROOT`, repacking EMUI 8 images, flashing `KERNEL`/`RECOVERY_RAMDISK`, USB ACM first boot.
3. **[03 · 迁移正常启动与华为 BFMR 握手](docs/03-normal-boot-and-bfmr.md)** — Flashing normal `RAMDISK`, solving the 600-second eRecovery panic via `/dev/hw_bfm`.
4. **[04 · 硬件驱动、原生 Panfrost GNOME 桌面与省电调优](docs/04-hardware-and-desktop.md)** — Wi-Fi, Bluetooth, charge limit, 4 GiB LZ4 ZRAM, Mesa 25 + GNOME 48, PipeWire audio, 1.18 W headless mode.
5. **[05 · 部署实时监控指挥舱与 Android 配套 APP](docs/05-command-deck-panel.md)** — Deploying `frd-panel`, LAN-first + public SSH relay failover, building the Android APK.
6. **[06 · 救砖指南、USB 应急救援与已知问题](docs/06-troubleshooting-and-recovery.md)** — Initramfs USB ACM/RNDIS rescue shell, rolling back to stock EMUI 8, known limitations.

---

## Disclaimer

Flashing low-level partitions (`KERNEL`, `RAMDISK`, `RECOVERY_RAMDISK`, GPT `userdata` resizing) carries inherent risk of data loss or soft-bricking. **Always back up `nvme`, `oeminfo`, `modemnvm_*`, `secure_storage`, `KERNEL`, `RAMDISK`, and `RECOVERY_RAMDISK` before writing anything**, and never erase or overwrite modem/NV partitions.
