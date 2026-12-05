"""NeuralLinx command line.

  neurallinx                 open the app (same as `run`)
  neurallinx run [--profile NAME] [--variant NAME] [--fake]
  neurallinx selftest [--variant NAME|all] [--frames N] [--size WxH] [--in picture.ppm]
  neurallinx toggle          switch NR on/off in the running app (bind it to a global shortcut)
  neurallinx profiles        list profiles and which one this session picks
  neurallinx protons         list Proton builds found
  neurallinx pipeline-test   run the fake helper through the real protocol (no Proton, no GPU)
  neurallinx presets [--variant NAME]  ask the NR runtime which model presets it has
"""
import argparse
import os
import signal
import sys

from . import __version__, config, paths, profiles, proton


def cmd_profiles(_a):
    chosen = profiles.detect()
    for pid, p in profiles.load_all().items():
        mark = "*" if pid == chosen["id"] else " "
        print("%s %-18s %-55s [%s]" % (mark, pid, p["name"], p.get("status", "")))
    print("\n* = picked for this session (XDG_CURRENT_DESKTOP=%s)" % os.environ.get("XDG_CURRENT_DESKTOP", ""))


def cmd_protons(_a):
    builds = proton.find_builds()
    if not builds:
        print("no Proton builds found")
    for i, b in enumerate(builds):
        print("%s %s\n    version: %s\n    dxvk-nvapi: %s\n    wine: %s" % (
            "*" if i == 0 else " ", b["dir"], b["version"] or "?", b["nvapi"] or "MISSING", b["wine"] or "?"))


def cmd_toggle(_a):
    try:
        pid = int(open(paths.PIDFILE).read().strip())
        os.kill(pid, signal.SIGUSR1)
        print("toggled NeuralLinx (pid %d)" % pid)
    except (OSError, ValueError):
        print("NeuralLinx is not running")
        return 1
    return 0


def cmd_selftest(a):
    from . import selftest
    cfg = config.load()
    have = paths.nr_variants()
    if not have:
        print("no NR runtime in %s/nr" % paths.PAYLOAD)
        return 1
    variants = have if a.variant in (None, "all") else [a.variant]
    for v in variants:
        if v not in have:
            print("unknown variant %s (have: %s)" % (v, ", ".join(have)))
            return 1
    rep = selftest.run(cfg, variants, a.frames, a.size, a.input)
    return 0 if any(e["ok"] for _, e in rep) else 1


def cmd_presets(a):
    """Create a small feature for preset 0..8 with verbose NGX logging and report what the runtime says."""
    import re

    from . import helper_client, selftest
    cfg = config.load()
    cfg["launch"]["ngx_log"] = 2
    variant = a.variant or selftest.preferred_variant(cfg)
    print("asking %s about its model presets (one helper run, ~5 s)..." % variant)
    code, out, log, hlog = helper_client.run_oneshot(["--list-presets"], cfg, variant, tag="presets-" + variant,
                                                     echo=False)
    text = open(hlog, encoding="utf-8", errors="replace").read() if os.path.exists(hlog) else ""
    results = dict(re.findall(r"^PRESET (\d+) result=(0x[0-9a-fA-F]+)", text + "\n" + out, re.M))
    created = re.findall(r"Created feature \d+ \(output [^,]+, network [^,]+, preset=(-?\d+) -> ([^)]+)\)", text)
    fallback = re.findall(r"preset (-?\d+) is not available in this DLL build; falling back to shipping default "
                          r"preset (-?\d+) \('([^']*)'\)", text)
    configs = re.findall(r"DLSSNR:\s+\[(\d+)\] (\S+) \(backbone: ([^)]+)\)", text)
    if configs:
        print("\nnetwork configurations in this runtime:")
        for idx, name, backbone in dict.fromkeys(configs):
            print("  [%s] %s (backbone %s)" % (idx, name, backbone))
    print("\npreset  CreateFeature   uses")
    names = {}
    for p_, n_ in created:
        names.setdefault(p_, n_)
    falls = {p_: (d_, n_) for p_, d_, n_ in fallback}
    for p in range(9):
        r = results.get(str(p), "?")
        use = names.get(str(p), "")
        if str(p) in falls:
            use = "not in this build -> falls back to preset %s (%s)" % falls[str(p)]
        print("  %-5d %-14s  %s" % (p, r, use))
    print("\nfull log: %s" % hlog)
    return 0


def cmd_pipeline_test(_a):
    """Exercise shared memory + protocol with the fake helper and a synthetic frame."""
    import time

    import numpy as np

    from . import helper_client, wire
    cfg = config.load()
    cfg["launch"]["mode"] = "fake"
    shm = wire.SharedFrames(1920, 1080)
    h = helper_client.Helper(cfg, "fake", shm, echo=True)
    try:
        hello = h.handshake(10)
        print("HELLO", hello)
        w, hh = 1280, 720
        img = np.zeros((hh, w, 4), np.uint8)
        img[..., 0] = 200                     # B (BGRx input)
        img[..., 1] = 100                     # G
        img[..., 2] = 50                      # R
        shm.in_region(w, hh)[:] = img.tobytes()
        t0 = time.time()
        for _ in range(20):
            m = h.process(w, hh, wire.FMT_BGRX8, wire.FLAG_RESET, cfg["nr"])
        dt = (time.time() - t0) / 20 * 1000
        out = np.frombuffer(bytes(shm.out_region(w, hh)), np.uint8).reshape(hh, w, 4)
        print("DONE", wire.ngx_name(m["result"]), "round trip %.1f ms" % dt, "first pixel RGBA", out[0, 0].tolist())
        ok = m["type"] == wire.DONE and out[0, 0, 2] > out[0, 0, 0] and out[0, 0, 3] == 255
        print("pipeline-test:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        h.close()
        shm.close()


def cmd_run(a):
    from .app import NeuralLinxApp
    app = NeuralLinxApp(a.profile, a.variant, a.fake)
    return app.run([sys.argv[0]])


def main(argv=None):
    p = argparse.ArgumentParser(prog="neurallinx", description="NeuralLinx %s" % __version__)
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="open the app")
    r.add_argument("--profile", default=None)
    r.add_argument("--variant", default=None, help="NR runtime folder in payload/nr")
    r.add_argument("--fake", action="store_true", help="use the fake helper (no Proton/GPU)")
    s = sub.add_parser("selftest", help="test the neural renderer under Proton")
    s.add_argument("--variant", default="all")
    s.add_argument("--frames", type=int, default=30)
    s.add_argument("--size", default="1280x720")
    s.add_argument("--in", dest="input", default=None, help="a binary PPM (P6) picture to process")
    sub.add_parser("toggle", help="NR on/off in the running app")
    sub.add_parser("profiles", help="list profiles")
    sub.add_parser("protons", help="list Proton builds")
    sub.add_parser("pipeline-test", help="protocol test with the fake helper")
    pr = sub.add_parser("presets", help="list the NR runtime's model presets")
    pr.add_argument("--variant", default=None)
    a = p.parse_args(argv)
    paths.ensure_dirs()
    if a.cmd in (None, "run"):
        if a.cmd is None:
            a.profile, a.variant, a.fake = None, None, False
        return cmd_run(a)
    return {"selftest": cmd_selftest, "toggle": cmd_toggle, "profiles": cmd_profiles, "protons": cmd_protons,
            "pipeline-test": cmd_pipeline_test, "presets": cmd_presets}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main() or 0)
