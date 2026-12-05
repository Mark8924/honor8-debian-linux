# 第 5 篇：部署实时监控指挥舱与 Android 配套 APP

本项目自带一套**零第三方依赖、专为 Honor 8 硬件深度定制**的监控与远程控制全家桶（位于 [`panel/`](../panel/)）：

- **手机端后端（`panel/server/app.py`）**：纯 Python 3 标准库实现，1 Hz 实时 SSE 推送（无客户端连接时自动进入 10 秒低功耗休眠且**零子进程创建**），内置全双工 RFC 6455 WebSocket + Linux PTY 真彩 Zsh 终端。
- **响应式 Web 前端（`panel/web/`）**：4 套主题 + 一键浅色/深色切换、本地离线打包的 `xterm.js`、8 核 CPU / Mali GPU / 内存与 ZRAM 实时压缩率 / 12 区热成像 / 多日电量与断电曲线 / 硬件实验室 / 运行模式一键切换。
- **智能双通道（局域网直连优先 + 公网 SSH 反向中继回落）**：在家/宿舍/同局域网自动走毫秒级直连；出门切流量时自动无缝走公网 VPS SSH 隧道。
- **配套 Android APP（`panel/android/`）**：把双通道路由器与 JSch SSH 隧道内嵌进安卓应用，打开即用，还支持跟随浅色/深色主题动态切换桌面图标和 Android 12+ 启动页图标。

---

## 1. 在 Honor 8 上部署面板后端

```bash
# 把仓库中的 panel/ 目录拷贝到荣耀 8 后执行：
sudo mkdir -p /opt/frd-panel /etc/frd-panel /var/lib/frd-panel
sudo install -m 0755 panel/server/app.py /opt/frd-panel/app.py
sudo cp -r panel/web /opt/frd-panel/web
sudo install -m 0644 panel/deploy/frd-panel.service /etc/systemd/system/frd-panel.service

sudo systemctl daemon-reload
sudo systemctl enable --now frd-panel.service
```

首次启动会自动在 `/etc/frd-panel/token` 生成随机访问令牌（权限 `0600`）：

```bash
sudo cat /etc/frd-panel/token
```

现在在同一局域网的电脑或手机浏览器中打开：
```text
http://<荣耀8局域网IP>:8899
```
输入刚才获取的 Token 即可进入指挥舱！

---

## 2. （可选）搭建公网 SSH 反向中继实现外网无感穿透

如果你有一台公网 Linux 服务器（VPS），按 [`system/remote-relay/`](../system/remote-relay/) 中的最小权限方案即可同时实现 **SSH 穿透（22442）** + **面板穿透（22899）** + **局域网 IP 自动上报**：

### 2.1 在公网中继服务器上配置受限账号

1. 创建只允许反向端口转发的受限用户 `frd-honor8-relay` 与状态目录：
   ```bash
   sudo useradd -r -m -d /var/lib/frd-honor8-relay -s /usr/sbin/nologin frd-honor8-relay
   sudo mkdir -p /var/lib/frd-honor8-relay/.ssh /var/lib/frd-honor8-relay/status
   sudo chown frd-honor8-relay:frd-honor8-relay /var/lib/frd-honor8-relay/status
   ```
2. 部署 IP 上报接收脚本与 `sshd_config`：
   ```bash
   sudo install -m 0755 system/remote-relay/receiver.py /usr/local/libexec/frd-honor8-relay-receiver
   sudo install -m 0644 system/remote-relay/relay-sshd.conf /etc/ssh/sshd_config.d/70-frd-honor8-relay.conf
   # 将荣耀 8 生成的专用 Ed25519 公钥写入 /var/lib/frd-honor8-relay/.ssh/authorized_keys（0644）
   sudo sshd -t && sudo systemctl reload ssh
   ```
3. （若要给 Android APP 使用）再创建一个**仅允许读取 `current.json` 和转发 `127.0.0.1:22899`** 的最小权限只读账号 `frd-panel-viewer`（加入 `frd-honor8-relay` 组，绝不给 Shell 权限，确保即便手机丢失也不会泄露 VPS 权限）。

### 2.2 在 Honor 8 上部署上报与隧道服务

```bash
sudo mkdir -p /etc/frd/relay
sudo ssh-keygen -t ed25519 -N "" -f /etc/frd/relay/id_ed25519
ssh-keyscan -t ed25519 <你的公网VPS域名或IP> | sudo tee /etc/frd/relay/known_hosts

sudo install -m 0755 system/remote-relay/frd-relay.py /usr/local/libexec/frd-relay
sudo install -m 0644 system/remote-relay/frd-relay.service /etc/systemd/system/frd-relay.service
# 编辑 /etc/systemd/system/frd-relay.service，将 Environment=FRD_RELAY_HOST= 改为你的 VPS 地址
sudo systemctl daemon-reload
sudo systemctl enable --now frd-relay.service
```

---

## 3. 在 macOS 上配置智能双通道路由与 CLI

1. 保存荣耀 8 的面板令牌到 `~/.config/honor8-panel/token`（权限 `0600`）。
2. 复制 LaunchAgent 模板并修改路径与中继别名：
   ```bash
   cp panel/mac/com.honor8.panel.plist.example ~/Library/LaunchAgents/com.honor8.panel.plist
   # 编辑其中的 /PATH/TO、YOUR_USERNAME、HONOR8_RELAY_ALIAS、HONOR8_RELAY_HOST
   ```
3. 安装 CLI 工具：
   ```bash
   mkdir -p ~/.local/bin
   ln -sf "$PWD/panel/mac/honor8-panel" ~/.local/bin/honor8-panel
   honor8-panel start
   honor8-panel open
   ```
   支持子命令：`open` / `status` / `start` / `stop` / `restart` / `auto` / `lan` / `aliyun` / `probe` / `phone-start` / `phone-stop` / `phone-status`。

---

## 4. 自编译 Android 配套 APP（`Honor8 CommandDeck`）

本仓库开源完整的 Android 工程源码（Gradle 8.14 / AGP 8.13 / targetSdk 36 / minSdk 26），但出于安全考虑**不包含个人配置和签名密钥**。

1. 根据模板创建你自己的配置文件（已加入 `.gitignore`，不会被意外提交）：
   ```bash
   cp panel/android/app/src/main/assets/panel_config.example.json \
      panel/android/app/src/main/assets/panel_config.json
   ```
   按需填入你的 `panel_token`、`default_lan_ip`，以及可选的公网中继信息（若只走局域网，中继项可留占位符）。
2. 使用 JDK 17–21 与 Android SDK 编译：
   ```bash
   cd panel/android
   ./gradlew assembleRelease
   ```
3. 安装生成的 `app/build/outputs/apk/release/app-release.apk` 到你的主力手机即可。
   - 面板顶栏的 **`☀ 浅色` / `🌙 深色`** 按钮会自动记忆偏好，并在切回桌面时同步切换 APP 图标与 Android 12+ 启动图标。
   - **后续更新面板网页或后端时，只需更新荣耀 8 上的 `/opt/frd-panel/`，无需重新编译安装 APK！**

---

遇到启动异常或需要回滚原厂系统？请看最后一篇：**[第 6 篇：救砖指南、USB 应急终端与回滚原厂](06-troubleshooting-and-recovery.md)**。
