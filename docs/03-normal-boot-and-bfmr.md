# 第 3 篇：升级为正常开机直进 Linux（解决 600 秒掉进 eRecovery）

到目前为止，你的 Honor 8 是通过 **Recovery 模式** 启动 Debian 13 的。如果你想**像普通电脑/服务器一样，按下电源键或通电自动开机直接进 Linux**（并且以后 `sudo reboot` 也能直接回到 Linux，不再需要每次手动按音量上），需要完成两件关键工作：

1. 将 `initramfs-frd-v36-emmcroot.cpio.gz` 刷入 EMUI 8 的正常 **`RAMDISK`（16 MiB）** 分区；
2. 部署华为 **BFMR（Boot Failure Monitor & Recovery）正常启动完成握手**，防止开机 10 分钟整触发内核 Panic 自动跳进华为 eRecovery！

---

## 1. 原理解析：为什么普通开机 600 秒后会 Panic？

在 EMUI 8 上，当你用 Recovery 启动时，Bootloader 传入的内核命令行带有：
```text
enter_recovery=1 hw_bfm_enable=0
```
此时华为的 BFMR 启动看门狗处于关闭状态。

而当你切换为**正常启动**后，Bootloader 会传入：
```text
enter_recovery=0 hw_bfm_enable=1
```
华为内核里的 `bfm_process_upp` 会启动一个独立的 **600,000 ms（10 分钟）开机计时器**（注意：喂 `/dev/watchdog` **不能**重置这个计时器！）。在原厂 Android 里，系统启动完成后 `init` 会向 `/dev/hw_bfm` 发送启动成功通知；而原生 Linux 如果什么都不做，满 600 秒整时内核就会主动触发：

```text
[614.457794s][pid:1445,cpu7,bfm_process_upp]Kernel panic - not syncing: bootfail:dfx is not ready,so panic....
```

随后 Bootloader 捕获重置码 `0x40`（`KERNEL_AP_PANIC`），下次重启直接强行把手机拉进华为 **eRecovery** 界面！

### 解决方案：标准 `/dev/hw_bfm` 握手

在 Linux 正常挂载 `FRDROOT` 并完成核心服务启动后，只需在满足 `enter_recovery=0` 且 `hw_bfm_enable=1` 时，向 `/dev/hw_bfm` 发送一次标准 ioctl：

- 设备节点：`/dev/hw_bfm`
- ioctl 号：`SET_BOOT_STAGE = 0x40044207`
- 写入阶段值：`STAGE_BOOT_SUCCESS = 0x7fffffff`（4 字节无符号整数）

发送成功后，BFMR 阶段变为 `0x7fffffff`，600 秒计时器立即归零停表，整机即可 7×24 小时稳定运行（实测连续运行数周零异常）。

> **补充说明**：如果是**关机插着充电器**自动开机，Bootloader 会进入充电模式并传入 `hw_bfm_enable=0`；我们的内核与系统同样能完整启动 Debian 13，此时 BFMR 未开启，无需发送 ioctl。

---

## 2. 部署 BFMR 启动完成服务

本仓库 [`boot/bfmr/linux_boot_ready.py`](../boot/bfmr/linux_boot_ready.py) 提供了完整的参考实现（默认 `--check-only`，带完整的 cmdline 模式检查与防重复触发保护）。

如果你只需要一个最简洁、通用的开机一次性握手脚本（适用于通用 Debian 13 自建环境），也可以在确认正常模式（`enter_recovery=0` 且 `hw_bfm_enable=1`）且 `FRDROOT` 挂载正常后执行如下轻量级 Python 逻辑：

```python
#!/usr/bin/env python3
"""Minimal Huawei EMUI 8 BFMR boot-success notification for normal Linux boot."""
import array, fcntl, os
from pathlib import Path

SET_BOOT_STAGE = 0x40044207
STAGE_BOOT_SUCCESS = 0x7FFFFFFF

cmdline = set(Path("/proc/cmdline").read_text().split())
if "enter_recovery=0" not in cmdline or "hw_bfm_enable=1" not in cmdline:
    print("BFMR not active in this boot mode; skipping.")
    raise SystemExit(0)

fd = os.open("/dev/hw_bfm", os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
try:
    buf = array.array("I", [STAGE_BOOT_SUCCESS])
    fcntl.ioctl(fd, SET_BOOT_STAGE, buf, True)
    print("BFMR STAGE_BOOT_SUCCESS acknowledged.")
finally:
    os.close(fd)
```

将其保存为 `/usr/local/sbin/frd-bfmr-boot-ready`（`chmod 0755`），并创建 `/etc/systemd/system/frd-bfmr-boot-ready.service`：

```ini
[Unit]
Description=Honor 8 Huawei BFMR Normal-Boot Completion Handshake
After=local-fs.target NetworkManager.service ssh.service
ConditionPathExists=/dev/hw_bfm

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/frd-bfmr-boot-ready
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
```

启用服务（**务必在刷入正常 `RAMDISK` 之前先启用！**）：

```bash
systemctl daemon-reload
systemctl enable frd-bfmr-boot-ready.service
```

---

## 3. 重打包并刷入正常 `RAMDISK`（16 MiB）

在电脑上使用你第 1 篇备份的原厂 `ramdisk.img` 重打包（或 FRD-AL00 EMUI 8 直接使用 Release 中的 `ramdisk-linux-v36-normal-frd-al00-emui8.img`）：

```bash
python3 boot/repack_emui8_image.py ramdisk \
  --stock ~/honor8-private-backup/ramdisk.img \
  --payload initramfs-frd-v36-emmcroot.cpio.gz \
  --out ramdisk-linux-v36-normal.img
```

进入 Fastboot 刷入正常 `RAMDISK`：

```bash
fastboot flash ramdisk ramdisk-linux-v36-normal.img
fastboot reboot
```

> **如果 `misc` 分区里还残留着旧的 `boot-recovery` 引导命令**：开机可能仍先进 Recovery；确认正常 `RAMDISK` 已正确刷入且校验无误后，只将 `misc` 分区前 32 字节（BCB command 字段）清零即可切回默认正常开机（**切勿清空整个 `misc` 分区**，且务必先完整备份 `misc`）。

---

## 4. 验证正常启动通过（超过 650 秒不掉 eRecovery）

正常开机进入系统后，通过 SSH 检查：

```bash
# 1. 确认已经是正常模式（enter_recovery=0）
cat /proc/cmdline | tr ' ' '\n' | grep -E 'enter_recovery|hw_bfm_enable'

# 2. 确认 BFMR 握手服务已成功执行
systemctl status frd-bfmr-boot-ready.service

# 3. 持续观察 uptime 超过 11 分钟（> 660 秒）无重启
uptime
```

一旦顺利跨过 11 分钟，恭喜！你的 Honor 8 已经是一台**真正独立自主正常启动的原生 ARM64 Debian 13 设备**了！

接下来进入下一篇，点亮全部硬件外设、原生 Mali GPU 桌面与低功耗调优：**[第 4 篇：硬件驱动、原生 Panfrost GNOME 桌面与省电调优](04-hardware-and-desktop.md)**。
