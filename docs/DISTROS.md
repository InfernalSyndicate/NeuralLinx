# Running NeuralLinx on other distros

NeuralLinx needs three things from the system, and that's what varies between distros:

1. The **NVIDIA proprietary driver** (610+) with its Wine NGX file at `/usr/lib/nvidia/wine/nvngx.dll`.
2. **Proton** with dxvk-nvapi (from Steam, GE-Proton or proton-cachyos).
3. A compositor that gives a **click-through overlay hidden from capture**, plus the
   **screen-sharing portal + PipeWire**. This is the part that really differs — see the table.

`setup.sh` detects what's missing by importing the modules and probing the commands, so the
**checks work on any distro**. Only the package *names* differ, and those are mapped for
pacman, dnf, apt and zypper. On an immutable/atomic distro, use `scripts/distrobox-setup.sh`.

> **Tested so far:** only CachyOS + KDE Plasma 6 (Wayland) on an RTX 5080. Everything below is
> best-effort by design and needs testers. If you try one, please open an issue with the result.

## By distro

| Distro | Install with | Status | Notes |
|---|---|---|---|
| **CachyOS / Arch / EndeavourOS / Garuda** (KDE Wayland) | `./setup.sh --install --desktop` | **works** | The reference setup. |
| **Fedora / Nobara** (KDE Wayland) | `./setup.sh --install --desktop` | should work | dnf names mapped. KDE spin recommended (see GNOME note). |
| **openSUSE Tumbleweed** (KDE Wayland) | `./setup.sh --install --desktop` | experimental | zypper names mapped; may differ by version. |
| **Debian / Ubuntu / Pop!_OS** (KDE Wayland) | `./setup.sh --install --desktop` | experimental | `gtk4-layer-shell` packaging on apt is inconsistent; you may need to build it. |
| **Bazzite / SteamOS / ChimeraOS — desktop mode** | `bash scripts/distrobox-setup.sh` | experimental | Immutable base; build runs in an Arch container. |
| **Bazzite / SteamOS — Game Mode** (gamescope) | — | **not yet** | Capture works; presenting an overlay inside gamescope isn't implemented. See [FORKING.md](FORKING.md). |

## Compositor notes

- **KDE Plasma 6 (Wayland)** — full support. The overlay is hidden from capture by a KWin
  script (Plasma 6.6+), so it stays above fullscreen games.
- **Hyprland / wlroots / COSMIC** — layer-shell overlay works. Some wlroots portals only
  capture whole outputs, not a single window; profiles handle this. Pick with `--profile`.
- **GNOME** — capture works, but Mutter has no layer-shell, so there's no click-through
  overlay. NeuralLinx runs, but presenting would need a GNOME Shell extension (a fork item in
  [FORKING.md](FORKING.md)). Prefer a KDE session on GNOME-first distros for now.
- **X11** — supported via an override-redirect window (`--profile x11`), less tested than KDE.

## Immutable distros (how the container path works)

`scripts/distrobox-setup.sh` creates an Arch [distrobox](https://github.com/89luca89/distrobox)
with `--nvidia`, installs the build tools and libraries there, and builds the helper inside it.
Because distrobox shares your home, GPU, PipeWire socket and the desktop portal with the
container, capture and the overlay still use your real session, and Proton is found through
your shared Steam install. The script adds a host menu entry that launches NeuralLinx inside
the container. Override the container name or base image with `NEURALLINX_BOX` /
`NEURALLINX_BOX_IMAGE`.

## Forking further

Adding a new compositor backend or a per-game Vulkan-layer capture path is described in
[FORKING.md](FORKING.md). The helper, wire format and self-test don't change between distros —
only capture, presenter and the install step do.
