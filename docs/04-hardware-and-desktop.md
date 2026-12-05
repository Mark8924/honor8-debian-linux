# 第 4 篇：驱动补全、原生 GNOME 桌面、扬声器音频与省电调优

本篇覆盖把荣耀 8 打造成**“既能触控用原生 GPU 加速 GNOME 48，又能一键切进 1.18 W 超凉爽 24/7 服务器”**的全部核心配置。

---

## 1. 安装 14 个签名内核模块

从 [GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases) 下载 `kernel-4.4.23-frd24-bundle.zip` 到荣耀 8，把其中的 14 个签名 `.ko` 模块部署到 `/usr/lib/modules/4.4.23-frd24/`：

```bash
unzip kernel-4.4.23-frd24-bundle.zip -d /tmp/k24
sudo mkdir -p /usr/lib/modules/4.4.23-frd24/extra
sudo find /tmp/k24/modules -name '*.ko' -exec cp -v {} /usr/lib/modules/4.4.23-frd24/extra/ \;
sudo cp /tmp/k24/modules.builtin /usr/lib/modules/4.4.23-frd24/
sudo depmod -a 4.4.23-frd24
```

这 14 个模块包含：
- 显示驱动：`drm_kms_helper.ko`、`frd_dss.ko`
- Wi-Fi 驱动：`dev_wifi.ko`、`bcmdhd.ko`、`vio.ko`、`wlanfty.ko`
- 传感器 Hub：`industrialio.ko`、`kfifo_buf.ko`、`frd_sensorhub_iio.ko`
- NFC & PPPoE：`nfc.ko`、`nci.ko`、`nxp-nci.ko`、`nxp-nci_i2c.ko`、`pppoe.ko`

---

## 2. Wi-Fi（BCM43455）与蓝牙（BCM4345C0）

### 2.1 提取原厂固件

只读挂载原厂 `vendor` 分区（FRD-AL00 通常为 `/dev/mmcblk0p57`，以实际 `by-name/vendor` 为准）并拷贝 Wi-Fi 与蓝牙固件到 `/lib/firmware/brcm/`：

```bash
sudo mkdir -p /vendor /lib/firmware/brcm
sudo mount -o ro /dev/block/by-name/vendor /vendor 2>/dev/null || sudo mount -o ro /dev/mmcblk0p57 /vendor
sudo cp /vendor/firmware/fw_bcm43455_hw.bin /vendor/firmware/nvram_*43455*.txt /lib/firmware/brcm/ 2>/dev/null || true
sudo cp /vendor/firmware/BCM4345C0*.hcd /lib/firmware/brcm/ 2>/dev/null || true
```

### 2.2 部署 Hash 校验 Wi-Fi 加载器与蓝牙冷启服务

```bash
# Wi-Fi 加载器（只加载 SHA-256 严格匹配当前运行内核的 dev_wifi.ko + bcmdhd.ko）
sudo mkdir -p /etc/frd
sudo install -m 0755 system/wifi-bluetooth/frd-wifi-loader-v2.py /usr/local/sbin/frd-wifi-up
sudo install -m 0644 system/wifi-bluetooth/wifi-kernels-example.json /etc/frd/wifi-kernels-v2.json

# 验证并拉起 wlan0
sudo /usr/local/sbin/frd-wifi-up --check
sudo /usr/local/sbin/frd-wifi-up

# 连接 Wi-Fi
sudo nmcli device wifi list
sudo nmcli device wifi connect "<你的SSID>" password "<你的密码>"
```

蓝牙 UART（`/dev/ttyAMA4`）冷启脚本位于 [`system/wifi-bluetooth/frd-bt-attach-reviewed-v2.sh`](../system/wifi-bluetooth/frd-bt-attach-reviewed-v2.sh)（需要 `bluez`、`rfkill`、`hciattach`，并确保 `/lib/firmware/brcm/BCM4345C0_003.001.025.0161.0000.hcd` 已到位）。

---

## 3. 24/7 插电必备：硬件级充电上限保护（50–99%）

老手机长期插电做服务器最怕电池鼓包。`4.4.23-frd24` 内核内置了基于 **BQ25892** 硬件路径的充电上限控制与 **10% 回充迟滞**：
- 例如设为 `70%`：充到 `70%` 自动停止对电芯充电（外部供电直通系统负载，电池净电流趋近 `0 mA`），电量自然掉到 `≤60%` 时才重新补电。

部署方法（源码在 [`system/charge-limit/`](../system/charge-limit/)）：

```bash
sudo install -m 0755 system/charge-limit/frd-charge-limit /usr/local/sbin/frd-charge-limit
sudo install -m 0644 system/charge-limit/frd-charge-limit.service /etc/systemd/system/
sudo install -m 0644 system/charge-limit/org.frd.charge-limit.policy /usr/share/polkit-1/actions/
sudo systemctl daemon-reload
sudo systemctl enable frd-charge-limit.service

# 立即设为 70%（可持久化，重启自动恢复）
sudo frd-charge-limit 70
frd-charge-limit status
```

---

## 4. 内存护盾：4 GiB LZ4 ZRAM + 1.8 GiB 物理内存封顶

荣耀 8 物理内存约 **3.6 GiB**，且内置 eMMC 是 2016 年的闪存。相比会反复擦写损耗 eMMC 的磁盘 Swapfile，**ZRAM 内存压缩交换**速度快、零闪存磨损。

本项目的最佳实测参数（[`system/zram/`](../system/zram/)）：
- 虚拟 Swap 容量：**`4 GiB`**（`disksize = 4294967296`）
- 压缩算法：**`lz4`** + **8 并发压缩流**（匹配 Kirin 950 8 核，低延迟低发热）
- 物理内存占用上限：**`mem_limit = 1.8 GiB`**（压缩后最多占用物理内存的一半，防止内存雪崩导致整机卡死）
- 内核调优：`vm.swappiness=100`、`vm.page-cluster=0`（ZRAM 随机读无寻道惩罚，关闭预读最省内存）

一键部署：

```bash
sudo install -m 0755 system/zram/frd-zram-setup /usr/local/sbin/frd-zram-setup
sudo install -m 0644 system/zram/frd-zram.service /etc/systemd/system/
sudo install -m 0644 system/zram/60-frd-zram.conf /etc/sysctl.d/
sudo sysctl --system
sudo systemctl daemon-reload
sudo systemctl enable --now frd-zram.service

# 验证
swapon --show
cat /sys/block/zram0/mm_stat
```

同时强烈建议限制 `systemd-journald` 体积，防止日志撑爆 20 GB 系统盘：

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
cat <<'EOF' | sudo tee /etc/systemd/journald.conf.d/50-frd-size-limit.conf
[Journal]
SystemMaxUse=150M
MaxRetentionSec=14day
EOF
sudo systemctl restart systemd-journald
```

---

## 5. 原生 GPU 加速 GNOME 48 Wayland 桌面 & 手机交互体验

### 5.1 安装标准 GNOME 48 与 IBus 中文拼音

```bash
sudo apt-get install -y gnome-shell mutter gnome-control-center gnome-console \
  ibus ibus-libpinyin fonts-noto-cjk pipewire pipewire-pulse wireplumber rtkit \
  alsa-utils xwayland
```

### 5.2 部署预编译原生 Mali-T880 Panfrost (Mesa 25) + Mutter 48.7 + Clutter 修复

从 [GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases) 下载以下 2 个预编译包（源码补丁均位于 [`graphics/`](../graphics/)）：
- `frd-graphics-mesa25-mutter48-r18-runtime.zip`（包含 `mesa-runtime.tar.gz` 与 `mutter-runtime.zip`）
- `frd-clutter48-font-ownership-typelib.zip`

核心架构要点：
1. **Mesa 25.0.7 UK10.6** 通过独立私有库目录 + 隔离加载器命名空间提供给 GNOME 会话，不覆盖 Debian 官方系统库，普通 Wayland / Xwayland / GTK4 / Qt6 应用自动识别 **`Mali-T880 (Panfrost)`**，支持 **EGL 1.5 / OpenGL ES 3.1** 与 **DMA-BUF/PRIME** 零拷贝共享。
2. **Mutter 48.7 + Cogl GPU OOM 防护**：配合 Mesa 每设备 16 MiB BO 缓存封顶，在极高显存压力触发 `GL_OUT_OF_MEMORY` 时安全跳过单次异常绘制，不再引发 GNOME Shell 段错误崩退。
3. **Clutter 48.7 typelib 修复**：修正 `clutter_text_get_font_description` 所有权注解（`transfer-full` → `transfer-none`），根治软键盘与中文输入交互时的堆崩溃。

### 5.3 部署手机交互三件套（电源键 + 触控升频 + 竖屏窗口适配）

源码位于 [`system/display-input/`](../system/display-input/)：

```bash
# 1. 电源键短按亮/熄屏 + 黑屏自动 DPMS 周期自愈
sudo install -m 0755 system/display-input/power_key_display.py /usr/local/libexec/frd-power-key-display
sudo install -m 0644 system/display-input/frd-power-key-display.service /etc/systemd/system/

# 2. 触控事件瞬时 CPU/GPU 升频引擎（滑动丝滑，离手自动回落省电）
sudo install -m 0755 system/display-input/frd-touch-boost.py /usr/local/libexec/frd-touch-boost
sudo install -m 0644 system/display-input/frd-touch-boost.service /etc/systemd/system/

sudo systemctl daemon-reload
sudo systemctl enable --now frd-power-key-display.service frd-touch-boost.service

# 3. GNOME 竖屏窗口自适应扩展（以 frd 用户安装）
mkdir -p /home/frd/.local/share/gnome-shell/extensions/frd-window-placement@frd
cp system/display-input/frd-window-placement/* /home/frd/.local/share/gnome-shell/extensions/frd-window-placement@frd/
```

命令行硬件速查工具 [`system/tools/frd-hwstat.py`](../system/tools/frd-hwstat.py) 也可直接安装到 `/usr/local/bin/frd-hwstat`，终端敲一行 `frd-hwstat` 即可看电量、功耗、8 核频率、Mali GPU、ZRAM 与磁盘/网络速率。

---

## 6. 原生扬声器 ALSA / PipeWire 1.4.2 音频

源码在 [`audio/`](../audio/)，预编译 SPA 插件在 Release 的 `frd-pipewire142-preformat-props-arm64.zip`：
1. 将修复后的 PipeWire 1.4.2 `libspa-audioconvert.so` 放入 `/opt/frd-pipewire142-preformat-props-v1/`，配合 `96-frd-preformat-props.conf` 与 `81-frd-system-rtkit-v1.conf`（直连 RTKit 避开 Realtime Portal D-Bus 超时）。
2. 部署 `audio/desktop-audio/` 控制器与 `85-frd-speaker-quantum-v1.conf`，确保 `frd-desktop-audio.service` 在关机时早于 `alsa-restore.service` 排空 PCM 并关闭物理功放。

---

## 7. 进阶：一键切换「1.18 W 省电无头服务器模式」

如果荣耀 8 平时放在桌上长期当 Linux 服务器（跑 SSH、代理、定时任务、监控服务），**不需要一直开着 GNOME 桌面和音频守护**：

```bash
# 关闭桌面与音频，进入超凉爽无头省电模式
sudo systemctl stop frd-native-desktop.target
sudo systemctl reset-failed frd-native-standard15.service

# 需要用屏幕和桌面时，随时一键拉起（约 10–15 秒就绪）
sudo systemctl start frd-native-desktop.target
```

实测降温与省电收益非常显著：

| 指标 | 开启 GNOME 桌面（熄屏待机） | **省电无头模式** |
| --- | --- | --- |
| 进程创建频率（forks） | ~12 次/秒 | **0.4 次/秒（降低 ~30×）** |
| CPU 占用与频率 | ~5.8%（A72 偶发飙 2.30 GHz） | **0.4%（A53/A72 双锁底 480 MHz）** |
| 整机输入功耗 | ~2.15 W | **~1.18 W（几乎腰斩）** |
| 内存占用 | ~43% (~1.5 GiB) | **~22% (~811 MB，可用 2.86 GiB)** |
| SoC / 电池温度 | 36.3–40.7 °C | **~33.5 °C / 33.0 °C** |

> 下一篇将介绍如何部署 **Honor 8 实时监控指挥舱**，让你在电脑网页或主力安卓手机 APP 上一键监控所有传感器、使用真彩 Web 终端，并一键在「🧊 省电无头」与「🖥 GNOME 桌面」之间切换：**[第 5 篇：部署实时监控指挥舱与 Android 配套 APP](05-command-deck-panel.md)**。
