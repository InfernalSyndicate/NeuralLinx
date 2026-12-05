"""Finding a Proton build and starting the Windows NR helper under it.

Launch modes, because gaming distros ship Proton differently:
  proton  - `<proton>/proton runinprefix helper.exe ...` (Valve's script, no steam.exe in between, so the
            helper's stdin/stdout/stderr reach us - the "run" verb goes through steam.exe and loses them)
  proton-run - `<proton>/proton run ...`, kept for comparison
  umu     - `umu-run helper.exe ...` (umu-launcher; Steam Runtime container, the most portable)
  wine    - Proton's own wine binary run directly on an already initialised prefix (fastest start)
All three use the same prefix: paths.COMPAT/pfx.
"""
import glob
import os
import shutil
import signal
import subprocess
import sys
import time

from . import paths

SEARCH = [
    "~/.steam/root/compatibilitytools.d",
    "~/.local/share/Steam/compatibilitytools.d",
    "~/.steam/steam/compatibilitytools.d",
    "/usr/share/steam/compatibilitytools.d",
    "~/.local/share/Steam/steamapps/common",
    "~/.steam/steam/steamapps/common",
]

# Proton sets these itself; the "wine" mode has to set them by hand.
WINE_DIRECT_OVERRIDES = ("d3d12=n;d3d12core=n;dxgi=n;d3d11=n;d3d10core=n;d3d9=n;"
                         "nvapi=n;nvapi64=n;nvofapi64=n;nvcuda=b")


def _nvapi_dll(d):
    for pat in ("files/lib/wine/nvapi/x86_64-windows/nvapi64.dll", "files/lib64/wine/nvapi/x86_64-windows/nvapi64.dll",
                "dist/lib64/wine/nvapi/nvapi64.dll"):
        hit = glob.glob(os.path.join(d, pat))
        if hit:
            return hit[0]
    return ""


def _wine_bin(d):
    for rel in ("files/bin/wine", "files/bin/wine64", "dist/bin/wine64", "dist/bin/wine"):
        p = os.path.join(d, rel)
        if os.access(p, os.X_OK):
            return p
    return ""


def find_builds():
    """Proton builds on this machine, best first: ones that bundle dxvk-nvapi, then newest."""
    seen, out = set(), []
    for base in SEARCH:
        base = os.path.expanduser(base)
        for d in glob.glob(os.path.join(base, "*")):
            script = os.path.join(d, "proton")
            if not os.path.isfile(script):
                continue
            real = os.path.realpath(d)
            if real in seen:
                continue
            seen.add(real)
            try:
                with open(os.path.join(d, "version"), encoding="utf-8", errors="replace") as vf:
                    version = vf.read().strip()
            except OSError:
                version = ""
            out.append({"dir": d, "name": os.path.basename(d), "version": version,
                        "nvapi": _nvapi_dll(d), "wine": _wine_bin(d), "mtime": os.path.getmtime(script)})
    out.sort(key=lambda b: (bool(b["nvapi"]), b["mtime"]), reverse=True)
    return out


def pick_build(choice="auto"):
    if choice and choice != "auto":
        d = os.path.expanduser(choice)
        for b in find_builds():
            if os.path.realpath(b["dir"]) == os.path.realpath(d) or b["name"] == choice:
                return b
        raise RuntimeError("Proton build not found: %s" % choice)
    builds = find_builds()
    if not builds:
        raise RuntimeError("no Proton build found - install proton-cachyos or GE-Proton")
    return builds[0]


def steam_root():
    for p in ("~/.steam/steam", "~/.local/share/Steam", "~/.steam/root"):
        p = os.path.expanduser(p)
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~/.steam/steam")


def base_env(extra=None):
    env = dict(os.environ)
    # The launcher preloads gtk4-layer-shell for our GTK overlay; Wine must not inherit it.
    pre = [p for p in env.get("LD_PRELOAD", "").split(":") if p and "layer-shell" not in p]
    if pre:
        env["LD_PRELOAD"] = ":".join(pre)
    else:
        env.pop("LD_PRELOAD", None)
    env.update({
        "PROTON_ENABLE_NVAPI": "1",       # Proton copies the driver's nvngx.dll into the prefix and enables dxvk-nvapi
        "DXVK_ENABLE_NVAPI": "1",
        "PROTON_HIDE_NVIDIA_GPU": "0",
        "WINEDEBUG": env.get("WINEDEBUG", "-all"),
        "DXVK_LOG_LEVEL": env.get("DXVK_LOG_LEVEL", "warn"),
        "VKD3D_DEBUG": env.get("VKD3D_DEBUG", "warn"),
        "DXVK_NVAPI_LOG_LEVEL": env.get("DXVK_NVAPI_LOG_LEVEL", "info"),
    })
    for k, v in (extra or {}).items():
        env[str(k)] = str(v)
    return env


def resolve_mode(mode):
    # "auto" means Valve's proton script: it sets up the prefix and the NVIDIA
    # bits itself and needs nothing beyond a Proton build.
    return mode if mode in ("proton", "proton-run", "umu", "wine") else "proton"


def helper_command(args, launch_cfg, build=None):
    """argv + env that start nlx_nr.exe with `args` under the configured launcher."""
    paths.ensure_dirs()
    if launch_cfg.get("mode") == "fake":
        # tests/fake_helper.py: same protocol, no Proton, no GPU - for testing capture and the overlay.
        fake = os.path.join(paths.ROOT, "tests", "fake_helper.py")
        return [sys.executable, fake] + args, dict(os.environ), "fake", None
    mode = resolve_mode(launch_cfg.get("mode", "auto"))
    build = build or pick_build(launch_cfg.get("proton", "auto"))
    env = base_env(launch_cfg.get("extra_env"))
    exe = paths.HELPER_EXE
    if not os.path.isfile(exe):
        raise RuntimeError("helper not built: run ./setup.sh (needs mingw-w64-gcc)")
    if mode == "umu":
        umu = shutil.which("umu-run")
        if not umu:
            raise RuntimeError("umu-run not installed (sudo pacman -S umu-launcher), or set launch.mode to proton")
        env.update({"WINEPREFIX": os.path.join(paths.COMPAT, "pfx"), "PROTONPATH": build["dir"],
                    "GAMEID": "umu-neurallinx", "STORE": "none"})
        argv = [umu, exe] + args
    elif mode == "wine":
        if not build["wine"]:
            raise RuntimeError("no wine binary inside %s" % build["dir"])
        if not os.path.isfile(os.path.join(paths.COMPAT, "pfx", "drive_c", "windows", "system32", "nvngx.dll")):
            raise RuntimeError("the prefix has no nvngx.dll yet: run the self-test once with launch.mode proton")
        env.update({"WINEPREFIX": os.path.join(paths.COMPAT, "pfx"), "WINEDLLOVERRIDES": WINE_DIRECT_OVERRIDES,
                    "WINEFSYNC": "1"})
        argv = [build["wine"], exe] + args
    else:
        env.update({"STEAM_COMPAT_DATA_PATH": paths.COMPAT,
                    "STEAM_COMPAT_CLIENT_INSTALL_PATH": steam_root(),
                    "SteamAppId": "0", "SteamGameId": "0"})
        verb = "run" if mode == "proton-run" else "runinprefix"
        if verb == "runinprefix":
            # "run" sets these overrides itself; "runinprefix" does not, and without them Wine uses its
            # own d3d12/dxgi (a fake "GTX 470", no NVAPI) instead of Proton's vkd3d-proton/DXVK/dxvk-nvapi.
            user = env.get("WINEDLLOVERRIDES", "")
            env["WINEDLLOVERRIDES"] = WINE_DIRECT_OVERRIDES + (";" + user if user else "")
        argv = [os.path.join(build["dir"], "proton"), verb, exe] + args
    return argv, env, mode, build


def common_args(cfg, variant, log_file=None):
    lc = cfg["launch"]
    appdata = os.path.join(paths.NGX_DATA, variant)      # one folder per runtime: NGX overwrites its logs
    os.makedirs(appdata, exist_ok=True)
    extra = ["--log", paths.to_windows(log_file)] if log_file else []
    return extra + ["--dll-dir", paths.to_windows(paths.nr_dir(variant)),
            "--appdata", paths.to_windows(appdata),
            "--init-api", str(lc.get("init_api", "auto")),
            "--init-order", str(lc.get("init_order", "version-first")),
            "--ngx-log", str(int(lc.get("ngx_log", 1)))]


def wineserver_kill(build):
    """Stop every Wine process of our prefix (a dead launcher can leave them holding the GPU)."""
    env = dict(os.environ, WINEPREFIX=os.path.join(paths.COMPAT, "pfx"))
    ws = os.path.join(build["dir"], "files", "bin", "wineserver")
    if not os.access(ws, os.X_OK):
        ws = shutil.which("wineserver") or ""
    if ws:
        try:
            subprocess.run([ws, "-k"], env=env, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass


def stop_process(proc, build, grace=5.0):
    if proc is None:
        return
    deadline = time.monotonic() + grace
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
    if build:
        wineserver_kill(build)
