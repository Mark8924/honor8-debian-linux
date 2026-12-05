# Honor 8 Command Deck — Real-Time Monitoring & Hardware Control Panel

A zero-dependency Python 3 + HTML/CSS/JS real-time dashboard and companion Android APK built specifically for Honor 8 running Debian 13.

## Highlights

- **Smart-Sleep Telemetry Engine**: 1 Hz live SSE streaming while a browser/APK is connected; drops to 10-second polling with **zero subprocess forks** when idle (~0.4% CPU / ~1.18 W whole-phone draw in headless mode).
- **Full Hardware Visibility**:
  - 8-core Kirin 950 (4×A53 + 4×A72) per-core load & cluster frequencies
  - ARM Mali-T880 MP4 utilization, frequency & `trans_stat` residency
  - RAM + live **ZRAM (`mm_stat`)** compression ratio, physical RAM footprint & `mem_limit`
  - Battery voltage/current/power, USB-C `Vbus`/`Ibus`, hardware charge limit, and multi-day UPower outage curve
  - 12-zone board thermal heatmap + 3 thermal cooling throttling gauges
- **Direct Hardware Controls**:
  - **One-click Mode Switcher**: `🧊 Headless Power-Save` vs `🖥 GNOME Desktop` (stops/starts `frd-native-desktop.target`)
  - Hardware battery charge limit (`60% / 70% / 80% / 90% / off`)
  - Screen wake/sleep (Mutter D-Bus), backlight slider, RGB notification LED (with 3-min auto-off & zero-spam deduplication), camera torch (0–9), vibrator / find-phone, PipeWire volume
- **Interactive TrueColor Web Terminal**: Full-duplex RFC 6455 WebSocket + Linux PTY (`xterm.js` bundled locally for offline LAN use, `root` / `frd` Zsh, mobile virtual keybar).
- **4 Themes + Light/Dark Toggle**: Obsidian Neon, Cyber Pulse, Terminal Matrix, and Porcelain Light.
- **Dual-Route Auto-Failover (LAN First + Public SSH Relay)**:
  - `panel/mac/`: macOS local proxy (`127.0.0.1:8899`) + `honor8-panel` CLI + LaunchAgent template.
  - `panel/android/`: Native Android WebView wrapper with embedded JSch SSH tunnel, automatic LAN-vs-Relay switching, persistent theme memory, and dynamic Light/Dark app icon & Android 12+ SplashScreen switching.

## Quick Deploy on Honor 8

```bash
sudo mkdir -p /opt/frd-panel /etc/frd-panel
sudo cp panel/server/app.py /opt/frd-panel/app.py
sudo cp -r panel/web /opt/frd-panel/web
sudo cp panel/deploy/frd-panel.service /etc/systemd/system/frd-panel.service
sudo systemctl daemon-reload
sudo systemctl enable --now frd-panel.service

# Retrieve the auto-generated access token:
sudo cat /etc/frd-panel/token
```

Open `http://<HONOR8_LAN_IP>:8899` in any browser and enter the token.

## Building the Companion Android APK

1. Copy the config template and fill in your own values (never commit `panel_config.json`!):
   ```bash
   cp panel/android/app/src/main/assets/panel_config.example.json \
      panel/android/app/src/main/assets/panel_config.json
   ```
2. Build with JDK 17–21 and Android SDK (API 36):
   ```bash
   cd panel/android
   ./gradlew assembleRelease
   ```
   Output APK: `panel/android/app/build/outputs/apk/release/app-release.apk`.

See [`docs/05-command-deck-panel.md`](../docs/05-command-deck-panel.md) for the complete dual-route relay and APK setup guide.
