"""Where NeuralLinx keeps things."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAYLOAD = os.path.join(ROOT, "payload")
PROFILES = os.path.join(ROOT, "profiles")
HELPER_EXE = os.path.join(ROOT, "helper", "build", "nlx_nr.exe")

_xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
_xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
_xdg_run = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"

DATA = os.environ.get("NEURALLINX_DATA") or os.path.join(_xdg_data, "neurallinx")
CONFIG_DIR = os.environ.get("NEURALLINX_CONFIG") or os.path.join(_xdg_cfg, "neurallinx")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
COMPAT = os.path.join(DATA, "compat")          # STEAM_COMPAT_DATA_PATH; the Wine prefix is COMPAT/pfx
NGX_DATA = os.path.join(DATA, "ngx")           # NGX's writable app-data / log folder
LOGS = os.path.join(DATA, "logs")
SELFTEST = os.path.join(DATA, "selftest")
PIDFILE = os.path.join(_xdg_run, "neurallinx.pid")


def nr_variants():
    """NR runtime folders in payload/nr, each holding one nvngx_dlssnr.dll."""
    base = os.path.join(PAYLOAD, "nr")
    out = []
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if os.path.isfile(os.path.join(base, name, "nvngx_dlssnr.dll")):
                out.append(name)
    return out


def nr_dir(variant):
    return os.path.join(PAYLOAD, "nr", variant)


def to_windows(path):
    """A Linux path as Wine sees it through the Z: drive."""
    return "Z:" + os.path.abspath(path).replace("/", "\\")


def ensure_dirs():
    for d in (DATA, CONFIG_DIR, COMPAT, NGX_DATA, LOGS, SELFTEST):
        os.makedirs(d, exist_ok=True)
