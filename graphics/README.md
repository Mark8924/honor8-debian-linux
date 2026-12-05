# Native Mali-T880 (Panfrost UK10.6) & GNOME 48 Graphics Stack

Unlike legacy Halium / libhybris ports that wrap Android's proprietary Mali blobs and SurfaceFlinger/HWC2, this project runs a **pure standard Linux graphics stack** on Kirin 950's **ARM Mali-T880 MP4**:

```text
Standard Wayland / Xwayland / GTK4 / Qt6 Apps
        │
        ▼
GNOME Shell 48 + Mutter 48.7 (Cogl OOM Guard + Clutter Typelib Fix)
        │  standard GBM / EGL 1.5 / GLES 3.1 / DMA-BUF PRIME
        ▼
Mesa 25.0.7 Native Panfrost UK10.6 Backend (16 MiB BO Cache Cap)
        │  /dev/mali0 (UK10.6 + DMA-Fence) & /dev/dri/card0 (DRM/KMS)
        ▼
Kernel 4.4.23-frd24 (frd_dss.ko + Hardware TE Frame Pacing)
```

## Subdirectories

| Directory | Purpose |
| --- | --- |
| `mesa25-uk106-oom/` | Mesa 25.0.7 Panfrost UK10.6 adapter transforms (direct Mali kbase UK10.6 ioctl backend, surfaceless/EGLDevice discovery, 16 MiB per-device BO cache cap to prevent cross-process GPU OOM, `u_vbuf` NULL-base OOM guard) |
| `mutter-gpu-oom/` | Mutter 48.7 / Cogl patches (fused RGBA→BGRX orientation readback, FRD copy pool/budget, Cogl buffer-creation failure draw guard, implicit grab cleanup) |
| `clutter-font-ownership/` | Fixes Clutter 48.7 GIR/typelib ownership bug on `clutter_text_get_font_description` (transfer-full → transfer-none) that caused GNOME Shell heap crashes |
| `gnome-mobile/` | Daily startup guardian (`guardian.py` / `desktop_health.py`), mobile OSK height & touch layout patches, and IBus Chinese Pinyin candidate bar fix |

## Prebuilt ARM64 Runtime

To avoid cross-compiling Mesa 25 and Mutter 48.7 from scratch, download from [GitHub Releases](https://github.com/Mark8924/honor8-debian-linux/releases):

- `frd-graphics-mesa25-mutter48-r18-runtime.zip` (Mesa 25 UK10.6 + Mutter 48.7 libraries)
- `frd-clutter48-font-ownership-typelib.zip` (patched Clutter 48.7 typelib)

See [`docs/04-hardware-and-desktop.md`](../docs/04-hardware-and-desktop.md) for deployment details.
