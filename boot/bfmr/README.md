# Huawei BFMR Normal-Boot Completion Handshake

## Why Is This Needed?

When booting Honor 8 (EMUI 8) through **Recovery mode** (`enter_recovery=1`), Huawei's Boot Failure Monitor & Recovery (**BFMR**) is disabled (`hw_bfm_enable=0`).

However, once you migrate to **Normal Boot** (`enter_recovery=0 hw_bfm_enable=1`), Huawei's kernel runs an independent **600-second boot timer** (`bfm_process_upp`). Feeding `/dev/watchdog` does **not** satisfy BFMR. If userspace does not report boot completion within 600 seconds, the kernel triggers:

```text
Kernel panic - not syncing: bootfail:dfx is not ready,so panic....
```

The bootloader records `KERNEL_AP_PANIC` (`0x03000001`) and automatically diverts the next boot into **Huawei eRecovery**!

## How `linux_boot_ready.py` Solves It

In normal mode (`enter_recovery=0` and `hw_bfm_enable=1`), once Debian 13 has mounted `FRDROOT`, reached systemd PID 1, and brought up core services, `linux_boot_ready.py` issues the stock Huawei BFMR ioctl on `/dev/hw_bfm`:

- Device node: `/dev/hw_bfm`
- ioctl: `SET_BOOT_STAGE = 0x40044207`
- Value: `STAGE_BOOT_SUCCESS = 0x7fffffff`

Once acknowledged, the BFMR boot timer resets to `0` and the phone runs indefinitely in normal mode with zero 600-second panics.

> **Note on Charger Boot**: When booting while plugged in under charger mode (`hw_bfm_enable=0`), BFMR is already disabled by the bootloader; the boot-ready adapter detects `hw_bfm_enable=0` and exits cleanly without issuing an ioctl.

See [`docs/03-normal-boot-and-bfmr.md`](../../docs/03-normal-boot-and-bfmr.md) for the full step-by-step guide.
