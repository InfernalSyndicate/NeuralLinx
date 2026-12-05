"""The self-test: run the helper on a test picture with each NR runtime and record which one works."""
import json
import os
import re
import time

from . import helper_client, paths, wire

RESULT_FILE = os.path.join(paths.SELFTEST, "results.json")
LINE = re.compile(r"^SELFTEST (.*)$", re.M)


def _parse(text):
    m = None
    for m in LINE.finditer(text):
        pass
    if not m:
        return {}
    out = {}
    for kv in m.group(1).split():
        if "=" in kv:
            k, v = kv.split("=", 1)
            out[k] = v
    return out


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except (OSError, TypeError):
        return ""


def _explain(variant, helper_text):
    """On failure: the helper's own lines and the key lines of NGX's log for this runtime."""
    lines = [l for l in helper_text.splitlines() if l.startswith("[nlx-nr]") or l.startswith("SELFTEST")]
    if lines:
        print("--- helper (last lines) ---")
        print("\n".join(lines[-12:]))
    ngx = _read(os.path.join(paths.NGX_DATA, variant, "nvngx.log"))
    key = [l for l in ngx.splitlines() if re.search(r"error|fail|Error|Fail|snippet|feature|Feature", l)
           and "Override shared memory" not in l]
    if key:
        print("--- NGX log (%s) ---" % os.path.join(paths.NGX_DATA, variant, "nvngx.log"))
        print("\n".join(key[-12:]))
    if "nvLoadSignedLibraryW() failed" in ngx:
        print(">>> The driver's NGX loader refused this runtime (signature/validation check). "
              "Use an NVIDIA-signed runtime this driver accepts.")


def load_results():
    try:
        with open(RESULT_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def preferred_variant(cfg):
    """Configured variant, else the first one whose last self-test passed, else the first installed."""
    v = cfg["nr"].get("variant", "auto")
    have = paths.nr_variants()
    if v and v != "auto":
        return v if v in have else None
    res = load_results()
    for name in have:
        if res.get(name, {}).get("ok"):
            return name
    return have[0] if have else None


def run(cfg, variants, frames=30, size="1280x720", in_ppm=None, echo=True):
    paths.ensure_dirs()
    results = load_results()
    report = []
    for v in variants:
        out_ppm = os.path.join(paths.SELFTEST, "out-%s.ppm" % v)
        args = ["--selftest", "--frames", str(frames), "--size", size, "--out", paths.to_windows(out_ppm),
                "--intensity", str(cfg["nr"]["intensity"]), "--scaling", str(cfg["nr"]["scaling_ratio"]),
                "--preset", str(cfg["nr"]["preset"]), "--style", str(cfg["nr"]["style"]),
                "--passes", str(cfg["nr"].get("passes", 1))]
        if in_ppm:
            args += ["--in", paths.to_windows(in_ppm)]
        print("\n=== self-test: %s ===" % v, flush=True)
        t0 = time.time()
        hlog = ""
        try:
            code, out, log, hlog = helper_client.run_oneshot(args, cfg, v, tag="selftest-" + v, echo=echo)
        except Exception as e:  # noqa: BLE001
            code, out, log = -1, "", str(e)
        helper_text = _read(hlog)
        r = _parse(out) or _parse(helper_text)
        if not r.get("stage") == "done":
            _explain(v, helper_text)
        changed = float(r.get("mean_abs_diff", "0") or 0)
        black = float(r.get("black_fraction", "1") or 1)
        # The verdict is the helper's own report; the exit code is recorded but a crash
        # after a complete run (during teardown) does not make the NR result wrong.
        ok = r.get("stage") == "done" and wire.ngx_ok(int(r.get("result", "0"), 16)) and changed > 0.05 and black < 0.5
        entry = {"ok": ok, "exit": code, "stage": r.get("stage", "?"), "result": r.get("result", "?"),
                 "mean_ms": r.get("mean_ms"), "mean_abs_diff": r.get("mean_abs_diff"),
                 "black_fraction": r.get("black_fraction"), "color": r.get("color"), "log": log,
                 "helper_log": hlog, "output": out_ppm if os.path.exists(out_ppm) else None, "seconds": round(time.time() - t0, 1),
                 "when": time.strftime("%Y-%m-%d %H:%M:%S")}
        results[v] = entry
        report.append((v, entry))
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("\n=== summary ===")
    for v, e in report:
        verdict = "PASS" if e["ok"] else "FAIL"
        print("%-22s %s  stage=%s result=%s  %s ms/frame  picture change %s  black %s" % (
            v, verdict, e["stage"], e["result"], e["mean_ms"], e["mean_abs_diff"], e["black_fraction"]))
        print("%-22s log: %s" % ("", e["log"]))
        if e.get("helper_log"):
            print("%-22s helper log: %s" % ("", e["helper_log"]))
        if e["output"]:
            print("%-22s output image: %s" % ("", e["output"]))
    print("results saved to %s" % RESULT_FILE)
    return report
