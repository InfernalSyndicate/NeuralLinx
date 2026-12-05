<p align="center">
  <img src="assets/logo.png" alt="NeuralLinx" width="640">
</p>

<p align="center">
  <b>NVIDIA DLSS neural rendering (DLSS 5 NR) over your Linux desktop and games.</b><br>
  KDE Plasma Wayland · Proton · RTX 40/50 · no game files touched
</p>

---

NeuralLinx captures your screen (or one window) through the desktop's screen-sharing
portal, runs NVIDIA's neural renderer on each frame, and shows the result in a
click-through overlay on top. Mouse and keyboard go straight to the game underneath.

NVIDIA ships the NR runtime only as a Windows D3D12 DLL, and there is no Linux build. So the
neural pass runs in a small Windows helper under Proton, and everything else is native Linux.

> **Status: 0.2, experimental.** Developed and tested on CachyOS + KDE Plasma 6 (Wayland),
> RTX 5080, NVIDIA driver 620. Other setups have profiles but are less tested.

## Features

- **Whole screen or one window**: pick the source in the desktop's own dialog
- **Looks**: Natural (baseline), Faithful, Cinematic, Vivid, Photoreal, plus your own saved looks
- **Full NR controls**: model preset, style, intensity, local tone, local structure,
  character intensity and character mask; **1–5 chained passes**, shared settings or set per pass
- **Boost**: NR runs on a smaller frame and only its *change* is added to your
  full-resolution picture, so text and edges stay sharp
- **Before/after wipe** with an adjustable position
- **Pipelined**: the next frame is prepared while the GPU works on the current one
- **Global hotkeys**, screenshots, on-screen fps counter, NR frame-rate limit
- **Safety nets**: a watchdog hides a frozen overlay, and feedback-loop detection stops
  NR if the overlay ever captures itself
- **Profiles for other setups**: Hyprland, GNOME, wlroots, gamescope. See [docs/FORKING.md](docs/FORKING.md)

## Requirements

- An **NVIDIA RTX** GPU and the proprietary driver **610 or newer**, whose package includes
  `/usr/lib/nvidia/wine/nvngx.dll`
- **Proton** with dxvk-nvapi: Proton Experimental, proton-cachyos or GE-Proton
- `mingw-w64-gcc` (builds the helper), Python 3, PyGObject, pycairo, GTK 4,
  gtk4-layer-shell, GStreamer with the PipeWire plugin, numpy; OpenCV is optional (motion guides)
- An **NVIDIA-signed NR runtime** (`nvngx_dlssnr.dll`) from a game you own (see below)

## Install

```bash
git clone https://github.com/InfernalSyndicate/NeuralLinx.git
cd NeuralLinx
./setup.sh --install --desktop   # installs missing packages, builds the helper, adds a menu entry
```

`setup.sh` maps package names for pacman, dnf, apt and zypper. On an immutable distro
(SteamOS, Bazzite, ChimeraOS) run `bash scripts/distrobox-setup.sh` instead. Per-distro status
and compositor notes: **[docs/DISTROS.md](docs/DISTROS.md)**.

### The NR runtime

> **NeuralLinx ships no NVIDIA DLL.** NVIDIA does not permit redistributing `nvngx_dlssnr.dll`,
> and the driver only loads a copy **signed by NVIDIA**. You supply it yourself, from a game you
> own, **at your own risk**. NeuralLinx does not bypass the signature check.

`setup.sh` scans your games and imports a signed copy automatically. To do it on its own:

```bash
bash scripts/find-runtime.sh        # scans Steam/Heroic/Lutris, imports the newest signed copy
./neurallinx.sh selftest
```

Four PC games ship it as of December 2026: **War Thunder** (free to play — the no-cost way to
get it), **Hogwarts Legacy**, **Where Winds Meet** and **NBA 2K27**. If nothing is found, import
by hand or drop a file in — see **[docs/DLSS5-GAMES.md](docs/DLSS5-GAMES.md)** for details and
caveats:

```bash
bash scripts/import-runtime.sh "/path/to/Game/.../nvngx_dlssnr.dll"
```

The driver only loads runtimes **signed by NVIDIA**, and the scripts check the signature. On
driver 620 the signed **310.9.16** runtime (shipped with e.g. Hogwarts Legacy) works; the older
**310.8** build from NBA 2K27's early access was refused. If you've modded a game with
RenoDX/ReShade, its live DLL is unsigned — the signed original is kept in a `.renodx-backup`
folder, which the scanner searches too.

## Use

```bash
./neurallinx.sh run          # or "NeuralLinx" in the application menu
```

Pick the monitor, or the game window, in the dialog. The first time, KDE asks you to confirm
the shortcuts.

| Key | Action |
|---|---|
| **Insert** | NR on / off |
| **Scroll Lock** | show / hide the panel |
| **Pause** | screenshot (to `~/Pictures/NeuralLinx`) |
| **Ctrl+Alt+PgDn / PgUp** | smaller (faster) / larger (sharper) network |

Change keys under System Settings → Keyboard → Shortcuts → NeuralLinx.

**Whole screen on KDE:** NeuralLinx hides its own overlay from the screen capture with a
small KWin script it loads while running (Plasma 6.6+), so fullscreen games work. If that
fails it stops NR and tells you. Fallback:
`./neurallinx.sh run --profile kde-plasma-windowrule`, with games in borderless-windowed mode.

## Looks and NR settings

**Natural** is the baseline. It uses the settings DLSS 5 Deploy's RenoDX DLSS5 add-on runs
with: style Natural, intensity 1.0, local tone 0.43, structure 1.0, 2 passes. Change
anything and the look becomes **Custom**. **Save look** stores it under a name.
**Same settings for all passes** is on by default; turn it off to set each pass
individually. Looks are JSON files in [`looks/`](looks/); saved looks go to
`~/.config/neurallinx/looks/`.

## Performance

The status line in the panel shows output, capture and draw rates, NR's "picture change",
and a per-stage time breakdown. The main levers, in order:

1. **Cap the game's frame rate.** Every frame the game renders takes GPU time from NR.
2. **Passes:** each pass is another full NR evaluation.
3. **Network size** (with Boost on: 50–80% keeps edges sharp).
4. **NR frame limit:** leaves GPU headroom when the game needs it.

## Commands

```
./neurallinx.sh run [--profile NAME] [--fake]   the app (--fake: stand-in helper, no GPU/Proton)
./neurallinx.sh selftest [--variant NAME]       NR on a test picture with each imported runtime
./neurallinx.sh presets                         which model presets the runtime contains
./neurallinx.sh toggle                          NR on/off in the running app
./neurallinx.sh profiles | protons              desktop profiles / Proton builds found
bash scripts/probe.sh                           system report (probe-report.txt) for bug reports
```

## How it works

```
 screen / window ──portal + PipeWire──▶ NeuralLinx (Python, GTK 4)
                                          │ frame → /dev/shm (two slots, pipelined)
                                          ▼
                              nlx_nr.exe under Proton (C++, MinGW)
                              D3D12 → vkd3d-proton → NVIDIA Vulkan
                              NGX → the driver's Wine NGX → nvngx_dlssnr.dll
                                          │ result → /dev/shm
                                          ▼
                     click-through layer-shell overlay, hidden from capture
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · porting to other desktops/distros:
[docs/FORKING.md](docs/FORKING.md)

## Anti-cheat and fair play

NeuralLinx never touches a game's process or files. It reads finished frames from the
compositor, like OBS or Discord screen sharing, and draws in its own window. Some games'
rules still forbid visual filters or overlays in online play. That is your call to make.

## Credits

- NR parameters come from the runtime itself and from NVIDIA's public
  [DLSS SDK](https://github.com/NVIDIA/DLSS) headers
- The baseline look and the style/preset labels follow the
  [RenoDX](https://github.com/clshortfuse/renodx) DLSS add-ons (MIT) as configured by DLSS 5 Deploy
- Runs on [Proton](https://github.com/ValveSoftware/Proton),
  [vkd3d-proton](https://github.com/HansKristian-Work/vkd3d-proton) and
  [dxvk-nvapi](https://github.com/jp7677/dxvk-nvapi)

NeuralLinx is not affiliated with or endorsed by NVIDIA. NVIDIA, DLSS and RTX are trademarks
of NVIDIA Corporation.

## License

[MIT](LICENSE) for NeuralLinx's own code and assets. NVIDIA's runtimes are not included and
remain under NVIDIA's license.
