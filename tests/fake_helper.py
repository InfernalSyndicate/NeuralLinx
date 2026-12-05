#!/usr/bin/env python3
"""A stand-in for nlx_nr.exe that speaks the same protocol, for testing NeuralLinx without
Proton or a GPU (launch.mode "fake"). Instead of the neural pass it converts the frame to
RGBA and applies a visible but harmless grade (warmer, more contrast), so you can tell
the overlay is live.

  python3 tests/fake_helper.py --shm Z:\\dev\\shm\\neurallinx-...   (other helper flags are ignored)
"""
import mmap
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from neurallinx import wire  # noqa: E402

try:
    import numpy as np
except ImportError:
    np = None


def main():
    args = sys.argv[1:]
    if "--shm" not in args:
        print("usage: fake_helper.py --shm <path>", file=sys.stderr)
        return 2
    p = args[args.index("--shm") + 1]
    if p.startswith("Z:"):
        p = p[2:].replace("\\", "/")
    fd = os.open(p, os.O_RDWR)
    size = os.fstat(fd).st_size
    mm = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
    magic, ver, max_w, max_h, in_off0, out_off0, mvec_off, total, stride, slots, _ = \
        wire.SHM_HDR.unpack(mm[:wire.SHM_HDR.size])
    if magic != wire.SHM_MAGIC:
        print("[fake] bad shm header", file=sys.stderr)
        return 6
    out = sys.stdout.buffer
    # NLX_FAKE_NOISE=1 imitates NGX printing its log to stdout inside the protocol stream.
    noise = b"[2026-12-04 20:42:11] [NGXReportStatusFeedback:1138] Override shared memory open failure\n" \
        if os.environ.get("NLX_FAKE_NOISE") else b""
    out.write(wire.SYNC)
    out.write(noise)
    out.write(wire.pack(wire.HELLO, 0, max_w, max_h, 0, 0, 1))
    out.flush()
    print("[nlx-nr] fake helper ready, max %dx%d" % (max_w, max_h), file=sys.stderr, flush=True)
    stdin = sys.stdin.buffer
    while True:
        raw = stdin.read(64)
        if len(raw) < 64:
            break
        m = wire.unpack(raw)
        if m["type"] == wire.QUIT:
            break
        if m["type"] == wire.PASS:          # per-pass settings: no reply
            continue
        t0 = time.perf_counter()
        w, h = m["w"], m["h"]
        slot = (m["fmt"] >> wire.SLOT_SHIFT) & 0xFF
        fmt = m["fmt"] & 0xFF
        in_off, out_off = in_off0 + slot * stride, out_off0 + slot * stride
        n = w * h * 4
        if np is not None:
            a = np.frombuffer(mm, dtype=np.uint8, count=n, offset=in_off).reshape(h, w, 4)
            if fmt in (wire.FMT_BGRA8, wire.FMT_BGRX8):
                a = a[..., [2, 1, 0, 3]]
            rgb = a[..., :3].astype(np.float32)
            k = 0.5 + m["f"][0]                          # intensity drives the effect strength
            rgb = (rgb - 128.0) * (1.0 + 0.25 * k) + 128.0
            rgb[..., 0] *= 1.0 + 0.06 * k
            rgb[..., 2] *= 1.0 - 0.06 * k
            o = np.empty((h, w, 4), np.uint8)
            o[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
            o[..., 3] = 255
            mm[out_off:out_off + n] = o.tobytes()
        else:
            mm[out_off:out_off + n] = mm[in_off:in_off + n]
        ms = (time.perf_counter() - t0) * 1000
        out.write(noise)
        out.write(wire.pack(wire.DONE, m["seq"], w, h, 0, 0, 1, [0, ms, 0, ms]))
        out.flush()
    print("[nlx-nr] fake helper exiting", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
