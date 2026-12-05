# Changelog

## 0.2.0

- **Boost**: NR runs on a frame shrunk to the network size; only its change is upscaled and
  added to the full-resolution original (multi-threaded CPU composite), so text and edges stay sharp
- **Looks**: Natural (baseline from DLSS 5 Deploy's RenoDX settings), Faithful, Cinematic,
  Vivid, Photoreal; save and delete your own looks
- Per-pass settings (style, intensity, local tone, local structure, character intensity,
  character mask), shared across passes by default; **1–5 passes**
- Before/after wipe with an adjustable position; screenshots; on-screen fps counter;
  NR frame-rate limit; global hotkeys for NR, panel, screenshot and network size
- Pipelined frames (two shared-memory slots); motion field upsampling ~4× faster;
  only used capture frames are copied; high-priority GPU queue
- Whole-screen mode on KDE hides the overlay from capture with a KWin script, so it stays above
  fullscreen games; feedback-loop detection and a frozen-frame watchdog
- App icon and logo

## 0.1.0

- First working version: capture through the desktop portal, NR in a Windows helper under
  Proton (D3D12 + the driver's NGX), click-through layer-shell overlay, self-test, profiles
