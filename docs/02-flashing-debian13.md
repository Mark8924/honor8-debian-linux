# 第 2 篇：eMMC 分区改造与刷入 Debian 13

本篇目标：在不破坏原厂 `system` / `vendor` / `nvme` 的前提下，为 Debian 13 划分独立的内置 eMMC 根分区 **`FRDROOT`**，刷入自定义 Linux 内核与 initramfs，首次通过 USB 串口进入 Debian 13 并配置基础网络与 SSH。

---

## 1. 下载或构建所需文件

### 方式 A：直接从 GitHub Releases 下载预编译产物（最快）

从本仓库 **[Releases](https://github.com/Mark8924/honor8-debian-linux/releases)** 下载以下文件并核对 `SHA256SUMS.txt`：

1. `kernel-4.4.23-frd24-bundle.zip`（含 `Image-fit.gz`、`kernel.config` 与 14 个签名 `.ko` 模块）
2. `initramfs-frd-v36-emmcroot.cpio.gz`（936 KiB 通用 initramfs）
3. `debian13-trixie-arm64-frd-rootfs.tar.xz`（35 MiB 纯净 Debian 13 arm64 基础系统）
4. （可选，仅限 FRD-AL00 EMUI 8 直接使用）`kernel-4.4.23-frd24-frd-al00-emui8.img` 与 `recovery_ramdisk-linux-v36-emmcroot-frd-al00-emui8.img`

### 方式 B：用你本机备份的原厂镜像无损重打包（推荐，适配所有 FRD EMUI 8 型号）

解压 `kernel-4.4.23-frd24-bundle.zip` 得到 `Image-fit.gz`，然后使用本仓库的 [`boot/repack_emui8_image.py`](../boot/repack_emui8_image.py)：

```bash
# 1. 重打包 KERNEL（24 MiB）
python3 boot/repack_emui8_image.py kernel \
  --stock ~/honor8-private-backup/kernel.img \
  --payload Image-fit.gz \
  --out kernel-4.4.23-frd24.img

# 2. 重打包 RECOVERY_RAMDISK（32 MiB，首次安全试跑推荐先刷 Recovery！）
python3 boot/repack_emui8_image.py ramdisk \
  --stock ~/honor8-private-backup/recovery_ramdisk.img \
  --payload initramfs-frd-v36-emmcroot.cpio.gz \
  --out recovery_ramdisk-linux-v36.img
```

> **为什么先刷 `RECOVERY_RAMDISK` 而不是直接刷 `RAMDISK`？**
> 刷入 `RECOVERY_RAMDISK` 后，普通开机仍保留原厂引导（或仅靠 Recovery 验证系统），且 Recovery 模式下华为 BFMR 600 秒看门狗自动关闭（`hw_bfm_enable=0`）。等 Debian 13、`systemd` 和 SSH 都确认稳定，再在[第 3 篇](03-normal-boot-and-bfmr.md)迁移到正常开机 `RAMDISK`。

> 如果你想自己从零构建 `debian13-trixie-arm64-frd-rootfs.tar.xz`，可在一台 Linux 机器上直接运行 [`boot/build-debian13-rootfs.sh`](../boot/build-debian13-rootfs.sh)。

---

## 2. 规划存储分区：在 eMMC 上划分 `FRDROOT`

`initramfs-frd-v36-emmcroot.cpio.gz` 中的 [`/init`](../boot/init-v36-emmcroot.sh) 启动时会按严格顺序自动寻找根分区：

1. **优先内置 eMMC**（`/dev/mmcblk0p*`）：
   - 文件系统为 `ext4` 且卷标（Label）精确为 **`FRDROOT`**
   - 分区内存在 `/etc/debian_version`、可执行的 `/sbin/init-frd` 和 `/bin/bash`
   - 分区内 `/etc/frd-root-location` 包含以下两行防误挂校验：
     ```text
     FRD_ROOT=EMMC
     LABEL=FRDROOT
     ```
2. **回退 microSD 卡**（`/dev/mmcblk1p*`）：
   - 若内置 eMMC 未找到合法 `FRDROOT`，自动查找 microSD 上卷标为 **`FRDROOT_OLD`** 的 ext4 分区。
3. **自动进入 USB 应急救援模式**：
   - 若两者均未找到，不会死机，而是自动拉起 USB Composite Gadget：
     - **USB 串口根终端**：`/dev/ttyGS0`（电脑端识别为 USB ACM 串口）
     - **USB RNDIS 网卡**：手机端 `192.168.77.2/24`

### 推荐的两种部署路线

#### 路线 1（推荐，最安全）：先借助 microSD 或 TWRP 调整 GPT 分区

荣耀 8 32 GB 版原厂最后一个大分区是 `userdata`（通常是 `mmcblk0p60`，约 24 GB）。我们推荐**保留 4 GiB 给原厂 `userdata`（`p60`），把剩余 ~20 GiB 拆分为新建的 `mmcblk0p61` 并命名为 `FRDROOT`**：

1. **先把手机刷入 `KERNEL` 和 `RECOVERY_RAMDISK` 并进入 initramfs 救援 Shell**（也可在 TWRP 的 `adb shell` 中完成）：
   ```bash
   # 手机关机，按住音量下插线进 Fastboot
   fastboot flash kernel kernel-4.4.23-frd24.img
   fastboot flash recovery_ramdisk recovery_ramdisk-linux-v36.img
   ```
2. **首次不插根分区启动到 Recovery**：
   - 拔掉 USB 线，长按 **电源键 + 音量上** 直到进入 Recovery，等 10 秒后插回 USB 线。
   - 此时电脑上会出现一个新的 USB ACM 串口设备：
     - macOS：`/dev/cu.usbmodem*`
     - Linux：`/dev/ttyACM0`
   - 连接救援 Shell（无需密码）：
     ```bash
     # macOS 示例
     screen /dev/cu.usbmodem* 115200
     # Linux 示例
     minicom -D /dev/ttyACM0 -b 115200
     ```
3. **如果你打算先把 Debian 13 装在 microSD 卡上验证（零 eMMC 分区改动）**：
   - 在电脑上把 microSD 卡第一个分区格式化为 ext4 且卷标设为 **`FRDROOT_OLD`**：
     ```bash
     sudo mkfs.ext4 -L FRDROOT_OLD /dev/sdX1
     sudo mount /dev/sdX1 /mnt
     sudo tar -xJf debian13-trixie-arm64-frd-rootfs.tar.xz -C /mnt
     sudo sync && sudo umount /mnt
     ```
   - 插回手机，重启进入 Recovery 即可直接从 microSD 进 Debian 13！

4. **划分 eMMC `p61` (`FRDROOT`) 正式部署（约 20 GB 系统盘）**：
   > ⚠️ **高危操作提醒**：调整 GPT 分区表前，请先确认当前 `userdata` 分区号（用 `sgdisk -p /dev/block/mmcblk0` 或 `parted /dev/mmcblk0 print` 查看），并先备份主/备 GPT 表头！
   - 在 TWRP 或从 microSD 启动后的 Linux 中，使用 `gdisk` / `parted`：
     1. 备份当前 GPT：`sgdisk --backup=/tmp/gpt-orig.bin /dev/mmcblk0`
     2. 删除原 `userdata`（假设为 `p60`），在同一**精确起始扇区**重建一个 **4 GiB** 的 `p60`（名仍为 `userdata`）。
     3. 在紧随其后的扇区新建 **`p61`**（占满剩余全部空间，约 20 GiB），GPT 分区名设为 `FRDROOT`，类型代码 `8300`（Linux filesystem）。
     4. 刷新分区表并格式化：
        ```bash
        partprobe /dev/mmcblk0
        mkfs.ext4 -L FRDROOT /dev/mmcblk0p61
        ```
     5. 挂载并解压 Debian 13 基础根文件系统 + 写入防误挂标记：
        ```bash
        mkdir -p /mnt/frdroot
        mount /dev/mmcblk0p61 /mnt/frdroot
        tar -xJf debian13-trixie-arm64-frd-rootfs.tar.xz -C /mnt/frdroot

        cat > /mnt/frdroot/etc/frd-root-location <<'EOF'
        FRD_ROOT=EMMC
        LABEL=FRDROOT
        EOF

        # 同时把 kernel-4.4.23-frd24-bundle.zip 里的 14 个签名内核模块放进去
        mkdir -p /mnt/frdroot/usr/lib/modules/4.4.23-frd24/extra
        # (解压 bundle 内的 modules/**/*.ko 到 extra/，以及 modules.builtin 到 4.4.23-frd24/)
        sync
        umount /mnt/frdroot
        ```

---

## 3. 首次进入 Debian 13 并切换到 `systemd`

1. 拔线、长按 **电源 + 音量上** 进入 Recovery；等待约 15 秒后插回 USB 线，用 `screen /dev/cu.usbmodem* 115200` 连接。
2. 看到如下横幅即表示 **Honor 8 已成功从 eMMC 原生启动 Debian 13**：
   ```text
   ================================
   FRD Debian 13 root shell on ACM
   ================================
   Linux frd-linux 4.4.23-frd24 #24 SMP PREEMPT ... aarch64 GNU/Linux
   ```
3. **验证内核与分区**：
   ```bash
   uname -a
   cat /etc/debian_version
   df -h /
   ```
4. **联网并安装 `systemd`、OpenSSH、NetworkManager**：
   - 先把[第 1 篇](01-prerequisites-and-unlock.md)提取的 Wi-Fi 固件放到 `/lib/firmware/brcm/`，或临时通过 initramfs/USB 共享网络，然后安装完整基础环境：
     ```bash
     apt-get update
     apt-get install -y systemd systemd-sysv dbus openssh-server network-manager \
       wpasupplicant bluez rfkill sudo zsh curl vim git python3 htop zstd usbutils
     ```
   - 创建普通用户（本项目的桌面/音频服务默认面向 `uid=1000` 的 `frd` 用户）：
     ```bash
     useradd -m -u 1000 -s /usr/bin/zsh -G sudo,video,render,audio,input,netdev frd
     passwd frd
     passwd root
     ```
   - 配置 `/etc/fstab`（如有 microSD 卡扩展 `/home`，可在此挂载）：
     ```text
     LABEL=FRDROOT  /      ext4  defaults,noatime  0 1
     # 如需 microSD 挂载为 /home（按实际 UUID 替换）：
     # UUID=xxxx-xxxx  /home  ext4  defaults,noatime,nofail  0 2
     ```
   - **切换 `/sbin/init-frd` 为真正的 `systemd` 启动**：
     在确认 `systemd` 与 `ssh.service`、`NetworkManager.service` 都已启用后，将 `/sbin/init-frd` 改为修正 devtmpfs 权限并 `exec /sbin/init`（保留 USB ACM 根控制台为独立 systemd 服务 `frd-root-console@ttyGS0.service` 以防失联）：
     ```bash
     cat > /sbin/init-frd <<'EOF'
     #!/bin/sh
     chmod 0666 /dev/null /dev/zero /dev/full /dev/random /dev/urandom /dev/tty 2>/dev/null || true
     exec /sbin/init "$@"
     EOF
     chmod 0755 /sbin/init-frd
     ```
   - 同时强烈建议先创建一个 USB 串口根控制台服务 `/etc/systemd/system/frd-root-console@.service`，这样即便 Wi-Fi 没连上也能插 USB 线直接排错：
     ```ini
     [Unit]
     Description=FRD USB Root Console on %I
     After=systemd-udevd.service

     [Service]
     ExecStart=/sbin/agetty --autologin root --noclear %I 115200 vt100
     Restart=always
     RestartSec=2

     [Install]
     WantedBy=multi-user.target
     ```
     ```bash
     systemctl enable frd-root-console@ttyGS0.service ssh.service NetworkManager.service
     ```

确认 Recovery 模式下重启能自动进 `systemd`、自动连 Wi-Fi 并可 SSH 登录后，就可以进入下一篇：**[第 3 篇：升级为正常开机直进 Linux（解决 600 秒掉进 eRecovery）](03-normal-boot-and-bfmr.md)**！
