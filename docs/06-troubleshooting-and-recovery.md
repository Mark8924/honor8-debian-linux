# 第 6 篇：救砖指南、USB 应急终端与回滚原厂

在手机上折腾原生 Linux，**能随时进救援终端、能无损回滚**是最重要的底气。本篇汇总最常见的问题排查、应急救援通道和原厂恢复方式。

---

## 1. 三层防变砖保底通道

只要你没有破坏 Bootloader（`fastboot`）和基带/NV 分区，荣耀 8 拥有三层逐级兜底的救援手段：

### 第一层：USB ACM 串口根终端（`frd-root-console@ttyGS0`）
- 适用场景：Wi-Fi 断联、SSH 配置写坏、改坏防火墙/网络配置，但系统还能启动。
- 方法：插上 USB 线连接电脑，打开 `/dev/cu.usbmodem*`（macOS）或 `/dev/ttyACM0`（Linux），直接免密进入 root Shell 修复。

### 第二层：Initramfs 救援模式（USB ACM + USB RNDIS `192.168.77.2`）
- 适用场景：`FRDROOT` 文件系统损坏、误删 `/sbin/init-frd`、`systemd` 起不来或 `/etc/fstab` 写错导致无法启动。
- 方法：
  - `initramfs-frd-v36-emmcroot.cpio.gz` 若找不到合法 `FRDROOT`（或 `switch_root` 失败），会自动进入救援循环：
    - 串口 `/dev/ttyGS0` 提供 BusyBox root Shell；
    - USB RNDIS 网卡自动配置为 `192.168.77.2/24`；
  - 你也可以临时刷入 `recovery_ramdisk-linux-v36-emmcroot` 或准备一张带救援根系统的 microSD 卡，通过 `e2fsck -f /dev/mmcblk0p61` 修复根分区，或挂载 `FRDROOT` 改回错误配置。

### 第三层：Fastboot 线刷回滚（终极兜底）
- 适用场景：刷错内核无法点亮、卡开机 Logo 或陷入 eRecovery 循环。
- 方法：关机（或长按电源键 10 秒强制重启），在熄屏瞬间按住 **音量下** 并插入 USB 线进入 Fastboot 模式，刷回你在第 1 篇备份的原厂或已知良好的分区镜像。

---

## 2. 常见故障排查速查表

### Q1：正常开机运行正好 10 分钟后自动重启，并跳进华为 eRecovery 界面
- **原因**：华为 EMUI 8 普通启动的 BFMR 600 秒看门狗未收到启动完成握手，触发了 `bootfail:dfx is not ready,so panic....`。
- **解决**：
  1. 在 eRecovery 界面**不要点恢复出厂设置或在线下载恢复**！直接关机，拔掉 USB 线，按住 **电源 + 音量上** 进入 Linux Recovery。
  2. 检查并启用 [第 3 篇](03-normal-boot-and-bfmr.md) 的 `frd-bfmr-boot-ready.service`（向 `/dev/hw_bfm` 发送 `0x40044207` / `0x7fffffff`）。

### Q2：开机后屏幕黑屏，但 SSH 能连上
- **可能原因 A**：当前处于**省电无头模式**（`frd-native-desktop.target` 已停）。
  - 执行 `sudo systemctl start frd-native-desktop.target` 或在监控面板点击 `🖥 GNOME 桌面`。
- **可能原因 B**：背光状态与 Mutter DPMS 不同步（`brightness > 0` 但 `actual_brightness == 0`）。
  - 短按一次物理电源键，让 `frd-power-key-display.service` 自动执行一次 DPMS Off → On 自愈循环；或在面板点击「熄灭屏幕」再点「唤醒屏幕」。

### Q3：机身待机摸起来温热、功耗偏高（> 2 W）
- **排查顺序**：
  1. 用 `frd-hwstat` 或面板查看 `Vbus × Ibus` 功率与进程占用。
  2. 检查 RGB 指示灯是否有脚本高频写 `/sys/class/leds/`（华为 `hisi_led_set` 驱动每次写入都会打印内核日志，高频写入会导致 `journald` 狂写 eMMC 并推高 CPU）。
  3. 检查 `journalctl --disk-usage`，确保已配置 `SystemMaxUse=150M`。
  4. 若长期当无头服务器运行，直接关闭桌面进入省电无头模式（`sudo systemctl stop frd-native-desktop.target`），实测功耗可稳定在 **~1.18 W**、SoC **~33.5 °C**。

### Q4：Wi-Fi 无法加载，`frd-wifi-up` 报错拒绝
- **原因**：`frd-wifi-loader-v2.py` 启用了严格的内核版本 + 模块 SHA-256 校验，防止错配模块导致内核崩溃。
- **解决**：确认 `/usr/lib/modules/$(uname -r)/extra/{dev_wifi.ko,bcmdhd.ko}` 存在且为 root 所有（`0644`），并与 `/etc/frd/wifi-kernels-v2.json` 中的哈希与 `uname -v` 完全一致；同时确认原厂 `fw_bcm43455_hw.bin` 与 `nvram_*.txt` 已复制到 `/lib/firmware/brcm/`。

### Q5：重启后为什么 `repack_emui8_image.py` 报 `exceeds container limit`？
- **原因**：EMUI 8 的 `KERNEL` 分区在偏移 `11,337,728` 处保留了原厂 AVB 元数据，压缩后的内核 `Image.gz` 必须小于该偏移减去 2048 字节头部。
- **解决**：使用 `gzip -9` 压缩（本仓库 Release 中的 `Image-fit.gz` 已做最佳压缩，保留约 323 KiB 余量），或关闭内核调试符号（`CONFIG_DEBUG_INFO=n`）。

---

## 3. 无损回滚到原厂 EMUI 8

如果你某天想把荣耀 8 刷回原厂 Android / EMUI 8，只需进入 Fastboot，依次刷回你在第 1 篇备份的原厂三个引导分区即可（因为我们从未动过 `system`、`vendor` 和 `nvme`）：

```bash
fastboot flash kernel ~/honor8-private-backup/kernel.img
fastboot flash ramdisk ~/honor8-private-backup/ramdisk.img
fastboot flash recovery_ramdisk ~/honor8-private-backup/recovery_ramdisk.img
fastboot reboot
```

> 若第 2 篇曾缩小过 `userdata`（`p60`）以划分 `p61`（`FRDROOT`），刷回原厂后进入原厂 Recovery 做一次双清/格式化 `userdata`（或在 TWRP 中将 `p60` 与 `p61` 合并恢复原 GPT 备份）即可完整恢复出厂存储空间。

---

## 4. 已知限制（诚实清单）

- **音频**：当前仅完整验收板载扬声器连续播放与音量记忆；内建麦克风、3.5 mm 有线耳机自动切换、蓝牙 A2DP/HFP 音频尚未验收。
- **浏览器硬解**：Chromium 在默认 sandbox 下无法使用 PRIME/VAAPI 视频硬解（普通网页渲染正常）。
- **USB OTG 拓展坞**：U 盘读写可用，但部分多口拓展坞偶发 USB 主机断连重枚举。
- **深度休眠（S3 Suspend）**：系统挂起/唤醒后的音频与外设全链路尚未做完整实机验收；24/7 服务器场景推荐使用「省电无头模式 + 熄屏」代替深度挂起。
- **蜂窝基带 / 摄像头 / 指纹**：未实现。
