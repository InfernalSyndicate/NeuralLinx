"""Talking to the NR helper: start it under Proton, sync, send frames, read results."""
import collections
import os
import select
import subprocess
import threading
import time

from . import paths, proton, wire


class HelperError(RuntimeError):
    pass


def _log_path(tag):
    paths.ensure_dirs()
    return os.path.join(paths.LOGS, "%s-%s.log" % (tag, time.strftime("%Y%m%d-%H%M%S")))


class _StderrPump(threading.Thread):
    """Copies the helper's stderr (its log, plus Wine/Proton/vkd3d noise) to a file and a short ring."""

    def __init__(self, stream, path, echo=False):
        super().__init__(daemon=True)
        self.stream, self.path, self.echo = stream, path, echo
        self.tail = collections.deque(maxlen=200)

    def run(self):
        with open(self.path, "ab", buffering=0) as f:
            for line in iter(self.stream.readline, b""):
                f.write(line)
                text = line.decode("utf-8", "replace").rstrip()
                self.tail.append(text)
                if self.echo and (text.startswith("[nlx-nr]") or text.startswith("[ngx]")):
                    print(text, flush=True)


def run_oneshot(args, cfg, variant, tag="selftest", echo=True, timeout=300):
    """Run the helper once (self-test / probe). Returns (exit code, stdout text, launcher log, helper log)."""
    log = _log_path(tag)
    hlog = log[:-4] + ".helper.log"
    argv, env, mode, build = proton.helper_command(args + proton.common_args(cfg, variant, hlog), cfg["launch"])
    with open(log, "ab") as f:
        f.write(("$ %s\n[mode %s, proton %s]\n" % (" ".join(argv), mode, (build or {}).get("dir", "-"))).encode())
    p = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True)
    pump = _StderrPump(p.stderr, log, echo)      # the only reader of stderr
    pump.start()
    chunks = []
    reader = threading.Thread(target=lambda: chunks.append(p.stdout.read()), daemon=True)
    reader.start()                               # the only reader of stdout
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proton.stop_process(p, build, grace=0)
        raise HelperError("helper timed out after %d s (log: %s)" % (timeout, log))
    reader.join(5)
    pump.join(5)
    out = b"".join(c for c in chunks if c)
    if build:
        proton.wineserver_kill(build)
    return p.returncode, out.decode("utf-8", "replace"), log, hlog


class Helper:
    """A running helper in server mode, bound to one SharedFrames file."""

    def __init__(self, cfg, variant, shm, echo=False):
        self.cfg, self.variant, self.shm = cfg, variant, shm
        self.log = _log_path("helper")
        self.helper_log = self.log[:-4] + ".helper.log"
        args = ["--shm", paths.to_windows(shm.path)] + proton.common_args(cfg, variant, self.helper_log)
        self.argv, env, self.mode, self.build = proton.helper_command(args, cfg["launch"])
        with open(self.log, "ab") as f:
            f.write(("$ %s\n[mode %s, proton %s]\n" % (" ".join(self.argv), self.mode, (self.build or {}).get("dir", "-"))).encode())
        self.proc = subprocess.Popen(self.argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0, start_new_session=True)
        self.pump = _StderrPump(self.proc.stderr, self.log, echo)
        self.pump.start()
        self.seq = 0
        self.lock = threading.Lock()

    # -- low level
    def _read_exact(self, n, timeout):
        buf = bytearray()
        deadline = time.time() + timeout
        fd = self.proc.stdout.fileno()
        while len(buf) < n:
            left = deadline - time.time()
            if left <= 0:
                raise HelperError("helper did not answer within %.0f s" % timeout)
            r, _, _ = select.select([fd], [], [], min(left, 0.5))
            if not r:
                if self.proc.poll() is not None:
                    raise HelperError("helper exited (code %s)" % self.proc.returncode)
                continue
            chunk = os.read(fd, n - len(buf))
            if not chunk:
                raise HelperError("helper closed its output (code %s)" % self.proc.poll())
            buf += chunk
        return bytes(buf)

    def _sync(self, timeout):
        """Skip anything a launcher printed on stdout before the helper's marker."""
        window = b""
        deadline = time.time() + timeout
        while True:
            window = (window + self._read_exact(1, max(0.1, deadline - time.time())))[-len(wire.SYNC):]
            if window == wire.SYNC:
                return

    def _read_msg(self, timeout):
        """One 64-byte message. Anything before a message's magic (stray text on stdout) is skipped and logged."""
        magic = wire.MSG.pack(wire.MSG_MAGIC, *([0] * 7), *([0.0] * 8))[:4]
        head = self._read_exact(4, timeout)
        skipped = b""
        while head != magic:
            skipped += head[:1]
            head = head[1:] + self._read_exact(1, timeout)
            if len(skipped) > 1 << 20:
                raise HelperError("no protocol message in 1 MB of helper output")
        if skipped:
            with open(self.log, "ab") as f:
                f.write(b"[neurallinx] skipped non-protocol bytes on the helper's stdout:\n" + skipped + b"\n")
        return wire.unpack(head + self._read_exact(60, timeout))

    def handshake(self, timeout=120):
        """Wait for HELLO. The first start of a fresh prefix can take a minute (Proton sets it up)."""
        try:
            self._sync(timeout)
            hello = self._read_msg(timeout)
        except HelperError as e:
            raise HelperError("%s\n--- helper log tail ---\n%s\n(full log: %s)" % (e, "\n".join(self.tail()), self.log))
        if hello["type"] != wire.HELLO:
            raise HelperError("expected HELLO, got message type %d" % hello["type"])
        if not wire.ngx_ok(hello["result"]):
            raise HelperError("NGX init failed in the helper: %s\n%s\n(full log: %s)"
                              % (wire.ngx_name(hello["result"]), "\n".join(self.tail()), self.log))
        return hello

    # -- frames
    def process(self, w, h, fmt, flags, nr, mvec_scale=1.0, timeout=10.0, slot=0):
        """Run NR on the IN region of `slot`; the result is in that slot's OUT region when this returns."""
        return self.collect(self.submit(w, h, fmt, flags, nr, mvec_scale, slot), timeout)

    def submit(self, w, h, fmt, flags, nr, mvec_scale=1.0, slot=0, wipe=0.5):
        """Queue a frame without waiting; returns its sequence number for collect()."""
        with self.lock:
            self.seq += 1
            fmt = (fmt & 0xFF) | (slot << wire.SLOT_SHIFT)
            floats = [nr["intensity"], nr["local_tone"], nr["local_structure"], nr["skin_structure"],
                      float(nr["style"]), float(nr["preset"]), mvec_scale, nr["scaling_ratio"]]
            passes = max(1, min(wire.MAX_PASSES, int(nr.get("passes", 1))))
            flags |= passes << wire.PASSES_SHIFT
            wipe_permille = max(1, min(999, int(round(wipe * 1000))))   # only read with FLAG_SPLIT
            self.proc.stdin.write(wire.pack(wire.FRAME, self.seq, w, h, fmt, flags, wipe_permille, floats))
            return self.seq

    def set_passes(self, pass_params):
        """Send each pass's settings (NLX_PASS); passes not given are cleared. No reply."""
        with self.lock:
            for i in range(wire.MAX_PASSES):
                if i < len(pass_params):
                    p = pass_params[i]
                    floats = [p["intensity"], p["local_tone"], p["local_structure"], p["skin_structure"],
                              float(p["style"]), 1.0 if p["automask"] else 0.0]
                    self.proc.stdin.write(wire.pack(wire.PASS, 0, i, 0, 0, 0, 0, floats))
                else:
                    self.proc.stdin.write(wire.pack(wire.PASS, 0, i, 0, 0, 1, 0, []))

    def collect(self, seq, timeout=10.0):
        """Wait for the answer to frame `seq` (answers come in order)."""
        while True:
            m = self._read_msg(timeout)
            if m["type"] in (wire.DONE, wire.ERROR) and m["seq"] >= seq:
                return m

    def tail(self, n=40):
        return list(self.pump.tail)[-n:]

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.stdin.write(wire.pack(wire.QUIT))
                self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        proton.stop_process(self.proc, self.build)
