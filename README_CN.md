# 华为荣耀 8（FRD-AL00 / Kirin 950）刷入原生 Debian 13 Linux 全套开源项目

> English overview: **[README.md](README.md)** · 预编译产物下载：**[GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases)**

把一台 2016 年的**华为荣耀 8（Honor 8 / FRD-AL00 / 麒麟 950 / Mali-T880 MP4 / 4GB RAM）**，改造成一台真正运行**原生 Debian 13 (Trixie) arm64** 的口袋 Linux 工作站 + 24/7 超低功耗家庭/校园服务器（无头待机整机功耗仅 **~1.18 W**）——**不依赖 Android 容器、不依赖 Halium、不依赖 libhybris**！

---

## 项目核心特性

1. **EMUI 8 正常启动直进 Debian 13（告别 Recovery 借壳启动）**
   - 直接从内置 eMMC `FRDROOT`（ext4）以 `systemd` 作为 PID 1 启动，支持 microSD 挂载 `/home`。
   - 完整实现华为 `/dev/hw_bfm`（BFMR）正常启动完成握手，彻底消除普通模式 600 秒触发 `KERNEL_AP_PANIC` 自动弹入 eRecovery 的历史难题。
   - `initramfs` 内置 USB ACM 串口根终端（`/dev/ttyGS0`）+ USB RNDIS 网卡（`192.168.77.2`）应急救援，刷机试错极难变砖。
2. **零 libhybris 原生 Mali-T880 GPU 加速 + GNOME 48 Wayland 桌面**
   - 内核 `4.4.23-frd24` 提供原生 `frd_dss.ko` DRM/KMS + DMA-BUF/PRIME 桥接与硬件 TE 帧同步。
   - **Mesa 25.0.7 原生 Panfrost UK10.6** 后端直连 `/dev/mali0`（EGL 1.5 / OpenGL ES 3.1），限制每设备 16 MiB BO 缓存上限并附带 Mutter/Cogl GPU OOM 防崩保护。
   - 原生运行 **GNOME 48 Wayland**（GTK4、Qt6、Xwayland/GLX、2× 缩放、多点触控、软键盘中文 IBus 拼音、竖屏窗口适配扩展、电源键黑屏自愈、触控升频）。
3. **原生扬声器 ALSA / PipeWire 1.4.2 音频**
   - 直通 S1 扬声器硬件桥接 + PipeWire 1.4.2 首次播放前音量通知补丁 + RTKit 实时调度；空闲自动物理关闭功放，支持 0–100% 音量控制与重启记忆。
4. **24/7 长期插电服务器专项调优**
   - **硬件级充电上限保护**：内核暴露 `charge_control_end_threshold`（50–99%）与 10% 回充迟滞（例如设定 70% 后，充到 70% 停充供电直通，掉到 60% 再复充），长期插电不鼓包。
   - **4 GiB LZ4 ZRAM + 1.8 GiB 物理内存封顶**：针对 3.6 GiB 物理内存与老旧 eMMC 优化，零磁盘磨损扩展内存且防止内存雪崩。
   - **一键省电无头模式**：关闭 GNOME 与音频守护后，实测整机输入功率从 **2.15 W 降至 1.18 W**、CPU **0.4%（480 MHz 锁底）**、内存仅占 **22%（可用 2.86 GiB）**、SoC 温度 **~33.5 °C**，随时可一键拉起桌面。
5. **Honor 8 实时监控指挥舱（`panel/`）**
   - 纯 Python 标准库后端（连接时 1 Hz SSE 推送，空闲自动休眠且零子进程开销）+ 现代响应式前端（4 套主题 + 一键明暗切换 + 本地离线 `xterm.js` 真彩 WebSocket Zsh 终端 + 12 区热成像 + 多日电量/停电曲线 + 硬件实验室）。
   - 支持 **局域网直连优先 + 公网 SSH 中继无感回落**（macOS 本地路由器 + 独立 **Android 配套 APP 源码**，支持动态明暗图标与 Android 12+ SplashScreen）。

---

## 硬件适配状态一览

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| 正常启动 / Recovery 启动 | ✅ 正常 | EMUI 8 `KERNEL` + `RAMDISK` + `RECOVERY_RAMDISK` + BFMR 握手 |
| eMMC 系统盘 / microSD 扩展 | ✅ 正常 | eMMC `p61` (`FRDROOT`) + microSD (`/home`) |
| 屏幕显示（1080×1920 DSI） | ✅ 正常 | 原生 DRM/KMS (`frd_dss.ko`) + 硬件 TE 帧同步 + 滑动调背光 |
| Mali-T880 MP4 GPU 加速 | ✅ 正常 | 原生 Mesa 25 Panfrost UK10.6（非 libhybris） |
| GNOME 48 Wayland 桌面 | ✅ 正常 | GTK4 / Qt6 / Xwayland、触控、中文 IBus 软键盘 |
| 电源键亮熄屏 & 触控升频 | ✅ 正常 | `frd-power-key-display`（黑屏自愈）+ `frd-touch-boost` |
| Wi-Fi（BCM43455） | ✅ 正常 | 签名 `dev_wifi.ko` + `bcmdhd.ko`（需从本机提取原厂固件） |
| 蓝牙（BCM4345C0） | ✅ 正常 | `/dev/ttyAMA4` `hciattach` + BlueZ（需从本机提取 `.hcd`） |
| 板载扬声器音频 | ✅ 正常 | PipeWire 1.4.2 + WirePlumber + RTKit 连续播放与音量记忆 |
| 电池 / 充电上限 / 12 区温度 | ✅ 正常 | 硬件充电上限 50–99%、10% 迟滞、全板载热敏传感器 |
| RGB 通知灯 / 闪光灯 / 马达 | ✅ 正常 | 标准 sysfs 控制 |
| USB 救援串口 & RNDIS 网卡 | ✅ 正常 | initramfs 内置 `/dev/ttyGS0` 与 `192.168.77.2` |
| USB OTG（拓展坞 / U 盘） | 🟡 部分可用 | U 盘可正常读写，拓展坞多设备偶发断连 |
| 麦克风 / 3.5mm 耳机 / 蓝牙音频 | ⚪ 待适配 | 当前默认路由仅面向板载扬声器 |
| 蜂窝基带 / 摄像头 / 指纹 | ❌ 未实现 | 暂无 RIL、ISP 相机与指纹驱动栈 |

---

## 完整刷机与部署教程目录

按顺序阅读即可从零复现整套系统：

1. **[第 1 篇：准备工作、EMUI 8 基线、解锁与强制备份](docs/01-prerequisites-and-unlock.md)**
   - 机型与基线要求（为什么必须以 EMUI 8 / Android 8 为基线）、解锁说明、必须提前备份的分区（`nvme` / `oeminfo` 等）、如何从原机 `/vendor` 提取 Wi-Fi 与蓝牙固件。
2. **[第 2 篇：eMMC 分区改造与刷入 Debian 13](docs/02-flashing-debian13.md)**
   - `FRDROOT` 分区创建方案、使用通用重打包工具生成适配自己机型的 `KERNEL` / `RECOVERY_RAMDISK`、刷入镜像与通过 USB 串口进入 Debian 13 首次配置。
3. **[第 3 篇：升级为正常开机直进 Linux（解决 600 秒掉进 eRecovery）](docs/03-normal-boot-and-bfmr.md)**
   - 刷入正常启动 `RAMDISK`、清除 `misc` 引导标志、部署 `/dev/hw_bfm` BFMR 正常启动握手服务。
4. **[第 4 篇：驱动补全、原生 GNOME 桌面、扬声器音频与省电调优](docs/04-hardware-and-desktop.md)**
   - 安装 14 个签名内核模块、配置 Wi-Fi / 蓝牙、开启硬件充电上限与 4 GiB LZ4 ZRAM、部署原生 Mesa 25 + GNOME 48 + PipeWire 音频、以及切换至 1.18 W 无头省电服务器模式。
5. **[第 5 篇：部署 Honor 8 实时监控指挥舱与 Android 配套 APP](docs/05-command-deck-panel.md)**
   - 一键部署 `frd-panel.service`、搭建局域网直连 + 公网 SSH 反向中继双通道、配置 macOS 路由与编译自己的 Android 配套 APK。
6. **[第 6 篇：救砖指南、USB 应急终端与回滚原厂](docs/06-troubleshooting-and-recovery.md)**
   - 无法进系统时如何使用 initramfs USB 串口/RNDIS 救回系统、常见排错与无损回滚 EMUI 8。

---

## 安全与免责声明

- 本仓库及 Release **绝对不包含**任何华为闭源专有固件（如 `fw_bcm43455_hw.bin`、`BCM4345C0_*.hcd`）、设备唯一序列号/NV/oeminfo 分区或个人密钥凭证，请按教程从你自己的荣耀 8 设备合法提取。
- 刷写底层分区（`KERNEL`、`RAMDISK`、`RECOVERY_RAMDISK` 及调整 `userdata` GPT 分区）存在变砖与数据丢失风险，**请务必先完整备份关键分区**，切勿擦写 `nvme`、`oeminfo`、`modemnvm_*` 等基带与设备唯一分区。
