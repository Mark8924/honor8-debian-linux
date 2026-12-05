# Kernel `4.4.23-frd24` for Huawei Honor 8 (FRD / Kirin 950)

This directory contains the production kernel configuration, source patches, and verification manifests for **`4.4.23-frd24` (`#24 SMP PREEMPT`)**, built on Huawei's open-source EMUI 8 / Hi3650 Linux 4.4.23 kernel base (`a50d59442e0aa4f66a32d5eb06fa5dec902620f4`).

## Included Files

| File | Description |
| --- | --- |
| `kernel-4.4.23-frd24.config` | Exact `.config` of the running production kernel (`#24`) |
| `kernel-4.4.23-frd24.sha256sums.txt` | SHA-256 checksums for `Image.gz`, `Image-fit.gz`, `Module.symvers`, and all 14 signed `.ko` modules |
| `patches/0001-frd-charging-policy.patch` | Hardware battery charge limit (`charge_control_end_threshold`) via BQ25892 + single-shot FCP probe |
| `patches/0002-charge-resume-10-percent.patch` | 10% charging resume hysteresis (`charge_control_hysteresis`, e.g., stop at 70%, resume at ≤60%) |
| `patches/0003-drm-frd-hardware-frame-start.patch` | Huawei DSS hardware TE / frame-start pacing & DRM/KMS bridge (`frd_dss.ko`) |

## Key Kernel Capabilities (vs Stock EMUI 8)

- **Standard Debian 13 & systemd support**: `CONFIG_NAMESPACES`, `CONFIG_CGROUPS`, `CONFIG_DEVPTS_MULTIPLE_INSTANCES`, `CONFIG_SYSVIPC`, `CONFIG_CHECKPOINT_RESTORE`, `CONFIG_ANDROID_PARANOID_NETWORK=n`.
- **Native DRM/KMS + DMA-BUF/PRIME (`frd_dss.ko`)**: Exposes standard `/dev/dri/card0` (major 226) with hardware TE frame pacing and PRIME import/export for Mesa 25 Panfrost + GNOME Mutter Wayland (zero Android SurfaceFlinger/HWC2 needed).
- **Mali-T880 MP4 UK10.6 + DMA-Fence**: `CONFIG_MALI_DMA_FENCE=y`, finite memory budgets (256 MiB native / 256 MiB import / 512 MiB pool, 4096 regions) to prevent silent OOM crashes.
- **Native Speaker Audio Bridge**: Direct S1 speaker PCM bridge (`bridge-v6`) with serialized MAXIM PA state/readback and safe idle power-off.
- **Hardware Battery Charge Limit**: Exposes `/sys/class/hw_power/charger/charge_data/charge_control_end_threshold` (50–99% or `0` for stock) and `charge_control_hysteresis` (`10`).
- **4 GiB LZ4 ZRAM**: `CONFIG_ZRAM=y`, `CONFIG_ZRAM_LZ4_COMPRESS=y`, `CONFIG_ZRAM_MEMORY_TRACKING=y`, `mem_limit` supported.
- **14 Signed Loadable Modules**: Including `frd_dss.ko`, `drm_kms_helper.ko`, `bcmdhd.ko`, `dev_wifi.ko`, `frd_sensorhub_iio.ko`, and NFC modules.

## Prebuilt Binaries

Download `kernel-4.4.23-frd24-bundle.zip` and `kernel-4.4.23-frd24-frd-al00-emui8.img` from [GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases).

To repack `Image-fit.gz` for your own Honor 8 variant (`FRD-AL00`, `FRD-AL10`, `FRD-L09`, `FRD-L19`), use [`boot/repack_emui8_image.py`](../boot/repack_emui8_image.py):

```bash
python3 boot/repack_emui8_image.py kernel \
  --stock /path/to/your-stock-KERNEL.img \
  --payload Image-fit.gz \
  --out kernel-4.4.23-frd24.img
```

## Installing Kernel Modules on Honor 8

Extract the `modules/` tree from `kernel-4.4.23-frd24-bundle.zip` into `/usr/lib/modules/4.4.23-frd24/extra/` (and `modules.builtin` into `/usr/lib/modules/4.4.23-frd24/`), then run `depmod -a 4.4.23-frd24`.
