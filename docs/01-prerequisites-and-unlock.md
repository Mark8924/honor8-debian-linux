# 第 1 篇：准备工作、EMUI 8 基线、解锁与强制备份

> **核心原则**：在往手机写入任何字节之前，先确保处于 **EMUI 8（Android 8 / Linux 4.4）分区基线**，并完成关键底层分区的只读备份。

---

## 1. 适用机型与为什么必须用 EMUI 8 基线？

- **已完整实测机型**：华为荣耀 8 **FRD-AL00**（4 GB RAM / 32 GB 或 64 GB eMMC，HiSilicon Kirin 950 / `hi3650`，JDI R63452 1080×1920 屏幕，Synaptics `FRD_11080` 触控，BCM43455 Wi-Fi，BCM4345C0 蓝牙，BQ25892 充电管理，HI6402 音频编解码）。
- **其他衍生型号**（`FRD-AL10`、`FRD-L09`、`FRD-L19`）：同为 Kirin 950 / EMUI 8 架构，内核与 rootfs 通用，但刷机镜像请务必用本仓库的 `boot/repack_emui8_image.py` 基于**你本机备份的原厂镜像**重打包，切勿直接盲刷其他型号的完整分区镜像。

### 为什么不是 Android 6 (EMUI 4.1) 或 Android 7 (EMUI 5.0)？

| 维度 | EMUI 4.1 / 5.0（旧内核 3.10 / 4.1） | **EMUI 8 / Android 8（内核 4.4）** |
| --- | --- | --- |
| 分区格式 | 传统合并 `boot` / `recovery` | **拆分 `KERNEL`（24 MiB）+ `RAMDISK`（16 MiB）+ `RECOVERY_RAMDISK`（32 MiB）** |
| 内核基线 | 旧内核，现代 systemd/DRM 兼容差 | **Huawei Hi3650 Linux 4.4.23**，可平滑运行 Debian 13 与 `systemd 257` |
| 设备树与固件 | 与 4.4 驱动不兼容 | 原厂 `dts` / `vendor` / `tee` / `hifi` 直接匹配 4.4.23 驱动栈 |

因此，如果你的荣耀 8 目前停留在 EMUI 4.1 或 5.0，请先通过官方渠道或线刷包升级至 **EMUI 8.0（Android 8.0）**，确认可正常开机后再开始本教程。

---

## 2. 硬件与电脑环境准备

- **主机**：macOS 或 Linux（推荐装好 `adb`、`fastboot`、`python3`、`screen` 或 `minicom`）。
  - macOS：`brew install android-platform-tools`
  - Debian / Ubuntu：`sudo apt install android-tools-adb android-tools-fastboot python3 minicom`
- **数据线**：一根稳定的 USB Type-C 数据线（直连电脑 USB 口，避免经过劣质 Hub）。
- **microSD 卡（可选，强烈推荐）**：16–64 GB，可用于首次试跑过渡以及后续挂载为 `/home` 扩展存储。
- **已解锁 Bootloader（`PHONE Unlocked` / `FRP Unlock`）**：
  - 荣耀 8 属于老款麒麟 950 机型，进入 Fastboot 模式（关机后按住 **音量下** 插 USB 线）可确认解锁状态：
    ```bash
    fastboot oem get-bootinfo
    ```
  - 若尚未解锁，需要通过社区针对 Kirin 950 的解锁方案（如 PotatoNV 测试点短接获取临时/永久解锁码）先完成解锁。**解锁会清空用户数据，请提前备份手机资料。**

---

## 3. 强制备份：保命分区清单（千万别跳过！）

在 TWRP 或有 Root 权限的 Android Shell 下，查看 EMUI 8 分区符号链接：

```bash
ls -l /dev/block/bootdevice/by-name
# 或
ls -l /dev/block/platform/hi_mci.0/by-name
```

**以下两类分区必须在刷 Linux 前完整备份到电脑并妥善加密保存（切勿上传到任何公开网络！）**：

### A. 绝对不可丢失的设备唯一分区（千万不要写入或擦除！）

| 分区名 | 作用 |
| --- | --- |
| `nvme` | 设备校准、MAC 地址、SN 等核心 NV 信息 |
| `oeminfo` | 地区定制、型号、解锁状态与设备身份 |
| `modemnvm_factory` / `backup` / `system` / `update` | 基带射频校准数据 |
| `secure_storage` / `persist` / `frp` | 安全存储与出厂重置保护 |

### B. 刷机与回滚必需的原厂引导分区

| 分区名 | 大小 | 用途 |
| --- | ---: | --- |
| `kernel` | 24 MiB | 重打包自定义内核模板 & 回滚原厂 |
| `ramdisk` | 16 MiB | 重打包正常启动 Linux initramfs 模板 & 回滚原厂 |
| `recovery_ramdisk` | 32 MiB | 重打包 Recovery 救援 initramfs 模板 & 回滚原厂 |
| `recovery_kernel` / `dts` / `misc` | — | 回滚与诊断参照 |

在 TWRP 的 `adb shell` 中批量备份示例：

```bash
mkdir -p /tmp/frd-backup
BYNAME=/dev/block/bootdevice/by-name

for p in kernel ramdisk recovery_ramdisk recovery_kernel dts misc \
         nvme oeminfo modemnvm_factory modemnvm_backup modemnvm_system \
         modemnvm_update secure_storage persist frp; do
    if [ -e "$BYNAME/$p" ]; then
        dd if="$BYNAME/$p" of="/tmp/frd-backup/${p}.img" bs=1M
    fi
done
```

然后在电脑上拉取到本地安全目录（例如 `~/honor8-private-backup/`）：

```bash
mkdir -p ~/honor8-private-backup
adb pull /tmp/frd-backup/. ~/honor8-private-backup/
shasum -a 256 ~/honor8-private-backup/*.img > ~/honor8-private-backup/SHA256SUMS.txt
```

---

## 4. 从本机提取 Wi-Fi 与蓝牙原厂固件

因为法律与版权原因，本开源仓库**不分发**华为专有无线固件。请在清空或改写 Android 前（或保留原厂 `/vendor` 分区只读挂载后），从你自己的 Honor 8 的 `/vendor/firmware/` 或 `/system/etc/firmware/` 中提取以下文件备用：

- **Wi-Fi（BCM43455）**：
  - `fw_bcm43455_hw.bin`（及你机型对应的 `nvram_*.txt`，例如 `nvram_43455_hw_frd_al00.txt`）
- **蓝牙（BCM4345C0）**：
  - `BCM4345C0_003.001.025.0161.0000.hcd`（文件名视具体 EMUI 8 版本可能略有差异）

> **小技巧**：我们在后续分区方案中**完全保留原厂 `system` 与 `vendor` 分区不动**！进入 Debian 13 后，可以直接把原厂 `vendor` 只读挂载到 `/vendor`（`mount -o ro /dev/mmcblk0p57 /vendor`），随时从本机提取所需固件，且保留随时刷回原厂的能力。

---

完成上述备份后，进入下一篇：**[第 2 篇：eMMC 分区改造与刷入 Debian 13](02-flashing-debian13.md)**。
