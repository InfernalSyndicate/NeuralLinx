"""User settings: ~/.config/neurallinx/config.json, merged over the defaults below."""
import copy
import json
import os

from . import paths

DEFAULTS = {
    "profile": "auto",            # a file name in profiles/ (without .json) or "auto"
    "nr": {
        "variant": "auto",        # a folder in payload/nr, or "auto" (first that passes the self-test)
        "intensity": 0.7,         # 0..1, linear
        "local_tone": 0.25,
        "local_structure": 0.75,
        "skin_structure": -1.0,   # -1 = the runtime's default
        "style": 2,
        "preset": 1,              # DLSSNR.Hint.Render.Preset (1 = A)
        "scaling_ratio": 0.65,    # network size / output size: lower is faster
        "passes": 2,              # chained NR passes (1-5): each adds effect and GPU time
        "link_passes": True,      # every pass uses the same settings; off = each pass set individually
        "look": "natural",        # a file in looks/ (without .json), or "custom"; natural = the baseline
        "pass_params": [],        # per-pass settings, filled from the look (see neurallinx/looks.py)
    },
    "motion": "auto",             # "dis" (OpenCV optical flow), "off", or "auto" (dis when OpenCV is installed)
    "scene_cut": 0.12,            # mean luminance change (0..1) that resets temporal history
    "max_size": [3840, 2160],     # largest frame the shared memory is sized for
    "start_enabled": True,        # NR on as soon as the source is picked
    "split": False,               # before/after wipe on/off: left of the wipe untouched, right of it NR
    "wipe": 0.5,                  # wipe position, fraction of the width
    "boost": True,                # NR on a shrunk frame, its change added to the full-res original (sharp)
    "max_fps": 0,                 # NR frame-rate limit (0 = none): leaves GPU time to the game
    "fps_overlay": True,          # frame counter in the overlay's corner
    "screenshot_dir": "~/Pictures/NeuralLinx",
    "hotkeys": {                  # global shortcuts (desktop portal); change them in the desktop's settings
        "toggle-nr": "Insert",
        "toggle-panel": "Scroll_Lock",
        "screenshot": "Pause",
        "network-down": "CTRL+ALT+Page_Down",
        "network-up": "CTRL+ALT+Page_Up",
    },
    "capture_max_fps": 0,         # 0 = let PipeWire decide; e.g. 120 asks the compositor for up to 120 fps
    "hotkey": "Insert",           # global toggle key (desktop portal); "" to disable
    "launch": {
        "mode": "auto",           # "proton", "umu", "wine" or "auto" (profile decides)
        "proton": "auto",         # a Proton folder, or "auto" (newest build with dxvk-nvapi)
        "init_api": "auto",       # passed to the helper; see helper/nlx_nr.cpp
        "init_order": "version-first",
        "ngx_log": 1,
        "extra_env": {},
    },
    "restore_tokens": {},         # portal permission token per profile, so the picker does not ask every time
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    try:
        with open(paths.CONFIG_FILE, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        user = {}
    cfg = _merge(DEFAULTS, user)
    unr = user.get("nr") or {}
    if "look" not in unr and any(k in unr for k in ("intensity", "local_tone", "local_structure", "passes")):
        cfg["nr"]["look"] = "custom"      # a config from before looks existed: keep its values
    _init_passes(cfg["nr"])
    return cfg


def _init_passes(nr):
    """Fill per-pass settings: from the chosen look on first use, else migrate older single values."""
    from . import looks
    if not nr.get("pass_params"):
        all_looks = looks.load_all()
        if nr.get("look") in all_looks:
            looks.apply(nr, all_looks[nr["look"]])
            return
    looks.ensure_pass_params(nr)
    if nr.get("link_passes", True):
        looks.link(nr)


def save(cfg):
    os.makedirs(paths.CONFIG_DIR, exist_ok=True)
    tmp = paths.CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, paths.CONFIG_FILE)
