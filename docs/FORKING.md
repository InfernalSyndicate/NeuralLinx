# Forking NeuralLinx for other gaming setups

NeuralLinx is split so that a new distro or desktop usually needs only a **profile**,
and sometimes one new **backend**. The helper, the wire format and the self-test
stay the same everywhere.

## 1. Profiles (`profiles/*.json`)

```json
{
  "name": "My distro",
  "priority": 50,
  "status": "experimental",
  "match": {"desktop": ["KDE"], "session_type": "wayland", "env_set": ["SOME_VAR"]},
  "capture": {"backend": "portal", "source": "window", "cursor": "hidden"},
  "presenter": {"kind": "layer-shell", "monitor": "auto"},
  "launch": {"mode": "proton"},
  "notes": "shown to users"
}
```

* `match`: every key that is present must match. `desktop` is checked against
  `XDG_CURRENT_DESKTOP`, and `env_set` lists variables that must be non-empty. When
  several profiles match, the one with the highest `priority` wins. A profile with an
  empty `match` is only used when someone picks it with `--profile`.
* `capture.backend`: `portal` (source `window` or `monitor`) or `pipewire-node`
  (with `target` set to a PipeWire node name).
* `presenter.kind`: `layer-shell`, `fullscreen-window`, `window`, or `auto`.
  `gamescope-overlay` is reserved for the planned backend below.
* `launch.mode`: `proton`, `umu` or `wine`. Any `launch` key in config.json
  (`proton`, `extra_env`, …) applies on top of the profile.

Run `./neurallinx.sh profiles` to see which profile a session picks.

## 2. Where each piece plugs in

| Piece | File | Add a backend by |
|---|---|---|
| Capture | `neurallinx/capture.py` | a class that calls `on_frame(bytes, w, h, fmt, stride)`; wire it up in `Engine.start_capture` |
| Present | `neurallinx/presenter.py` | a class with `show/hide/submit/destroy/visible`; wire it up in `Engine.start_presenter` |
| Motion | `neurallinx/motion.py` | anything that fills the MVEC plane with RG16F current→previous pixels |
| Launch | `neurallinx/proton.py` | a new `mode` in `helper_command` |
| NR | `helper/nlx_nr.cpp` | unchanged across distros |

## 3. Known fork targets

**SteamOS / Bazzite / ChimeraOS Game Mode** (`profiles/steamos-gamemode.json`, status: planned).
Capture already works: gamescope publishes its composited picture as the PipeWire
node `gamescope`. What's missing is presenting inside the gamescope session. gamescope
composites X11 windows that carry the `GAMESCOPE_EXTERNAL_OVERLAY` atom above the game,
which is how MangoHud's `mangoapp` draws. A `gamescope-overlay` presenter would open
such a window on gamescope's Xwayland and draw the frames into it. Input goes to the
game because gamescope gives overlay windows no focus. Launch with `umu`, since
SteamOS has no system Proton outside Steam.

**Game inside gamescope on a desktop** (`profiles/gamescope-nested.json`).
Start the game with `gamescope -f -- %command%`. NeuralLinx reads the `gamescope` node
directly, with no portal dialog, and draws the usual layer-shell overlay.

**wlroots compositors without window capture** (`profiles/wlroots.json`).
`xdg-desktop-portal-wlr` only captures whole outputs. Either show the result on a
second monitor, or point `presenter.monitor` at a different output from the one captured.

**GNOME** (`profiles/gnome.json`). Mutter has no layer-shell, so there's no
click-through overlay. A GNOME Shell extension could draw an overlay actor; that would
be a new presenter.

**Per-game instead of per-desktop.** For lower latency, a Vulkan layer inside the game
could hand its swapchain images to the same helper. Projects such as DLSS5VKLayer do
this; their code is AGPL, so NeuralLinx would need its own implementation. The wire
format already carries everything such a layer needs: frames, motion and reset.

## 4. Other GPUs

NR is NVIDIA-only (RTX). A fork for AMD or Intel would replace the helper with a
different model behind the same wire format. Capture, presenter, profiles and the
control panel would carry over unchanged.
