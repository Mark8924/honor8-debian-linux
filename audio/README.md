# Native Speaker Audio Stack (ALSA + PipeWire 1.4.2 + WirePlumber)

Huawei Kirin 950's onboard speaker uses an Hi6402 codec + MAXIM smart PA routed through the direct S1 speaker path (`bridge-v6` in kernel `4.4.23-frd24`). Standard Linux desktop apps (Firefox, Chromium, mpv, GNOME Settings) play seamlessly through PipeWire / PulseAudio / ALSA.

## Components

| Directory | Purpose |
| --- | --- |
| `desktop-audio/` | Root audio lifecycle controller (`controller.py`, `linux_backend.py`, `profile.py`), systemd unit template (`frd-desktop-audio.service.in`), and `85-frd-speaker-quantum-v1.conf` |
| `pipewire-spa-fix/` | PipeWire 1.4.2 `audioconvert` SPA plugin patch (`preformat-props.patch`) fixing missing volume/mute property change notifications before first playback, plus RTKit scheduling config (`81-frd-system-rtkit-v1.conf`) |

## Key Fixes Included

1. **Direct S1 speaker routing & physical idle PA shutdown**: Onboard speaker PA stays physically powered OFF when no PCM stream is open; full 0–100% desktop volume range with no artificial softvol cap.
2. **Pre-playback volume control**: Fixes PipeWire 1.4.2 SPA `audioconvert` skipping `SPA_PARAM_Props` notification before audio format negotiation, allowing volume/mute changes and persistence before anything plays.
3. **RTKit real-time thread scheduling**: Routes PipeWire `module-rt` directly to system RTKit (`rtportal.enabled=false`, `rtkit.enabled=true`) to avoid desktop Realtime Portal D-Bus timeouts.
4. **ALSA shutdown ordering**: Ensures `frd-desktop-audio.service` drains PCMs and disarms PA *before* `alsa-restore.service` saves mixer state on shutdown.

## Prebuilt ARM64 Plugin

Download `frd-pipewire142-preformat-props-arm64.zip` from [GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases), or compile from `audio/pipewire-spa-fix/preformat-props.patch`.

## Current Scope / Limitations

- **Working**: Onboard speaker continuous music/video playback, volume/mute control & reboot persistence, idle PA power-off.
- **Not yet validated**: Internal microphone recording, 3.5 mm wired headset jack auto-switching, Bluetooth A2DP/HFP audio, cellular voice calls.
