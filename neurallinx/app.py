"""The NeuralLinx desktop app: a small control panel, the capture, the helper and the overlay."""
import collections
import os
import signal
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import numpy as np  # noqa: E402

from . import capture, config, helper_client, hotkeys, kwin, looks, motion, paths, presenter, profiles, selftest, wire  # noqa: E402

SCALING_STEPS = [0.5, 0.65, 0.8, 1.0]


def _green_sample(data, w, h, stride=None):
    """A 1/16 x 1/16 sample of byte 1 of each pixel (G in both BGRx and RGBA), as float32."""
    stride = stride or w * 4
    a = np.frombuffer(data, np.uint8, count=stride * h).reshape(h, stride)
    return a[::16, 1:w * 4:64].astype(np.float32)


class Engine:
    """Capture -> shared memory -> helper -> overlay, on a worker thread."""

    def __init__(self, app, cfg, prof, variant, status_cb):
        self.app, self.cfg, self.prof, self.variant = app, cfg, prof, variant
        self.status = status_cb
        self.enabled = bool(cfg.get("start_enabled", True))
        self.latest = capture.LatestFrame()
        self.stop_evt = threading.Event()
        self.portal = None
        self.gst = None
        self.helper = None
        self.shm = None
        self.present = None
        self.thread = None
        self.motion = motion.Motion(cfg.get("motion", "auto"), cfg.get("scene_cut", 0.12))
        self.stats = {"fps": 0.0, "ms": 0.0, "errors": 0}
        self.captured_at = None   # (x, y, w, h) of the captured monitor, when the portal says
        self.kwin_script = None   # path of the KWin script hiding our windows from capture
        self.app_log = os.path.join(paths.LOGS, "app-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
        self.stalled = False      # overlay hidden by the watchdog because no new frames came
        self.params_dirty = True  # per-pass settings must be (re)sent to the helper
        self.on_feedback = lambda: False   # the app replaces this to flip its switch off
        self.last_output = None   # (RGBA bytes, w, h) of the newest frame on screen, for screenshots

    # -- setup, main thread
    def start_capture(self):
        cap = self.prof["capture"]
        if cap["backend"] == "portal":
            self.portal = capture.PortalSession()
            tokens = self.cfg.setdefault("restore_tokens", {})      # one per profile: a window token
            node, fd, token, size = self.portal.start(cap.get("source", "window"), cap.get("cursor", "hidden"),
                                                      tokens.get(self.prof["id"], ""))
            if self.portal.position is not None and size:
                self.captured_at = (self.portal.position[0], self.portal.position[1], size[0], size[1])
            if token and token != tokens.get(self.prof["id"]):
                tokens[self.prof["id"]] = token
                config.save(self.cfg)
            self.gst = capture.GstCapture(self.latest.put, fd=fd, node=node,
                                          max_fps=self.cfg.get("capture_max_fps", 0))
        elif cap["backend"] == "pipewire-node":
            self.gst = capture.GstCapture(self.latest.put, target=cap.get("target", "gamescope"),
                                          max_fps=self.cfg.get("capture_max_fps", 0))
        else:
            raise RuntimeError("unknown capture backend %r" % cap["backend"])
        self.gst.start()

    def start_presenter(self):
        pres = self.prof["presenter"]
        kind = pres.get("kind", "auto")
        if kind == "auto":
            kind = "layer-shell" if presenter.layer_shell_usable() else "window"
        if kind == "gamescope-overlay":
            raise RuntimeError("the gamescope Game Mode presenter is not implemented yet (see docs/FORKING.md); "
                               "use the gamescope-nested profile from a desktop session")
        if (self.prof["capture"].get("source") == "monitor" and kind in ("layer-shell", "fullscreen-window")
                and pres.get("monitor", "auto") == "auto" and not pres.get("excluded_from_capture")):
            raise RuntimeError("capturing a whole monitor with an overlay on top would capture the overlay itself; "
                               "set presenter.monitor in the profile to a DIFFERENT output, or capture a window")
        monitor = pres.get("monitor", "auto")
        if monitor == "auto" and self.captured_at:
            monitor = presenter.monitor_at(*self.captured_at) or "auto"
        if pres.get("exclude_method") == "kwin-script":
            try:
                self.kwin_script = kwin.exclude_own_windows()
            except kwin.KWinError as e:
                raise RuntimeError("could not hide the overlay from capture (%s). Plasma 6.6+ is needed; "
                                   "or use --profile kde-plasma-windowrule" % e)
        self.present = presenter.Presenter(self.app, kind, monitor,
                                           click_through=bool(pres.get("click_through")))
        if self.present.output_name():
            self._say("Overlay on %s" % self.present.output_name())

    def start(self):
        self.start_capture()          # first: the portal tells which monitor was picked
        self.start_presenter()
        mw, mh = self.cfg.get("max_size", [3840, 2160])
        self.shm = wire.SharedFrames(mw, mh)
        self.thread = threading.Thread(target=self._run, name="neurallinx-engine", daemon=True)
        self.thread.start()

    # -- worker thread
    def _say(self, text):
        GLib.idle_add(self.status, text)
        try:
            with open(self.app_log, "a", encoding="utf-8") as f:
                f.write("%s  %s\n" % (time.strftime("%H:%M:%S"), text))
        except OSError:
            pass

    def _run(self):
        try:
            self._say("Starting the neural renderer under Proton (the first start sets up a Wine prefix)...")
            self.helper = helper_client.Helper(self.cfg, self.variant, self.shm)
            self.helper.handshake(timeout=180)
            self._say("Running (%s, %s)" % (self.variant, self.helper.mode))
        except Exception as e:  # noqa: BLE001 - shown to the user verbatim
            self._say("Could not start the helper:\n%s" % e)
            return
        try:
            self._loop()
        except helper_client.HelperError as e:
            self._say("The helper stopped:\n%s\n%s" % (e, "\n".join(self.helper.tail(15))))

    def _loop(self):
        """Two frames in flight: while the helper runs NR on frame N (one shared-memory slot), this
        thread copies and estimates motion for frame N+1 (the other slot), then collects N."""
        serial, frames, t_last, first_ok = 0, 0, time.monotonic(), False
        last_new = time.monotonic()
        reset_next = True
        slot = 0
        inflight = None                    # (seq, slot, w, h) of the frame the helper is working on
        arrived_last = self.latest.arrived
        acc = {"in": 0.0, "motion": 0.0, "wait": 0.0, "out": 0.0}   # summed ms per stage since the last status
        last_msg = None
        last_submit = 0.0
        # feedback-loop detector: recent outputs (the screen lags a frame or two), previous input
        fb = {"outs": collections.deque(maxlen=4), "in": None, "hits": 0}

        def finish(entry, show=True):
            """Collect a submitted frame and (optionally) put it on screen."""
            nonlocal frames, first_ok, reset_next, last_msg
            seq, s, w, h = entry
            t0 = time.perf_counter()
            m = self.helper.collect(seq)
            t1 = time.perf_counter()
            acc["wait"] += (t1 - t0) * 1000
            if m["type"] != wire.DONE or not wire.ngx_ok(m["result"]):
                self.stats["errors"] += 1
                if self.stats["errors"] in (1, 10, 100):
                    self._say("NR frame failed: %s (log: %s)" % (wire.ngx_name(m["result"]), self.helper.log))
                reset_next = True
                return
            if not show:
                return
            out = bytes(self.shm.out_region(w, h, s))
            self.present.submit(out, w, h)
            self.last_output = (out, w, h)
            fb["outs"].append(_green_sample(out, w, h))
            acc["out"] += (time.perf_counter() - t1) * 1000
            if not first_ok or self.stalled:
                first_ok, self.stalled = True, False
                GLib.idle_add(self.present.show)
            frames += 1
            last_msg = m

        while not self.stop_evt.is_set():
            if self.gst and self.gst.error:
                self._say("Capture stopped: %s" % self.gst.error)
                break
            # With a frame in flight, wait only briefly for the next capture: if none comes,
            # collect and show the one in flight instead of sitting on it.
            serial, frame = self.latest.wait_newer(serial, 0.02 if inflight else 0.5)
            if frame is None:
                if inflight:
                    finish(inflight)
                    inflight = None
                    continue
                # Watchdog: an overlay showing a frame that never updates is a frozen screen. Hide it;
                # with it gone the compositor repaints again, frames return and it comes back.
                if self.present.visible and time.monotonic() - last_new > 1.5:
                    self.stalled = True
                    GLib.idle_add(self.present.hide)
                    self._say("No new frames from the capture for 1.5 s - overlay hidden until they return")
                continue
            last_new = time.monotonic()
            if not self.enabled:
                if inflight:
                    finish(inflight, show=False)
                    inflight = None
                if self.present.visible:
                    GLib.idle_add(self.present.hide)
                self.stalled = True        # so the next processed frame shows the overlay again
                reset_next = True
                self.motion.reset()
                continue
            data, w, h, fmt_name, stride = frame
            if w > self.shm.max_w or h > self.shm.max_h:
                self._say("Frame %dx%d is larger than max_size %dx%d in config.json" % (w, h, self.shm.max_w,
                                                                                         self.shm.max_h))
                time.sleep(1)
                continue

            # Safety net: if the overlay is being captured, every captured frame is (nearly) the
            # previous OUTPUT, and NR keeps re-processing itself until the picture breaks down.
            cap = _green_sample(data, w, h, stride)
            outs = [o for o in fb["outs"] if o.shape == cap.shape]
            if outs and fb["in"] is not None and fb["in"].shape == cap.shape:
                d_out = min(float(np.mean(np.abs(cap - o))) for o in outs)
                d_in = float(np.mean(np.abs(cap - fb["in"])))
                if d_in > 1.0 and d_out < 0.25 * d_in:
                    fb["hits"] += 1          # the capture is NR's own recent output, not the game
                elif not (d_out < 0.5 and d_in < 1.0):
                    fb["hits"] = 0           # (an unchanging captured output keeps the count)
                if fb["hits"] >= 5:
                    self.enabled = False
                    GLib.idle_add(self.present.hide)
                    GLib.idle_add(self.on_feedback)
                    self._say("Stopped: the overlay is being captured (each frame is NR's own previous output), "
                              "which feeds NR back into itself. The overlay is not hidden from the screen capture "
                              "on this desktop - see the README (KWin script / window rule).")
                    fb["hits"] = 0
                    continue
            fb["in"] = cap

            # frame-rate limit: leave GPU time to the game
            limit_fps = float(self.cfg.get("max_fps") or 0)
            if limit_fps > 0:
                wait = last_submit + 1.0 / limit_fps - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
            last_submit = time.perf_counter()

            # prepare frame N+1 in the free slot while the helper works on frame N
            t0 = time.perf_counter()
            if stride != w * 4:
                data = np.frombuffer(data, np.uint8).reshape(h, stride)[:, :w * 4].tobytes()
            self.shm.in_region(w, h, slot)[:] = data
            t1 = time.perf_counter()
            flags = 0
            reset, has_mv = self.motion.step(data, w, h, fmt_name, self.shm.mvec_region(w, h, slot))
            t2 = time.perf_counter()
            acc["in"] += (t1 - t0) * 1000
            acc["motion"] += (t2 - t1) * 1000
            if reset or reset_next:
                flags |= wire.FLAG_RESET
                reset_next = False
            if has_mv:
                flags |= wire.FLAG_MVEC
            if self.cfg.get("split"):
                flags |= wire.FLAG_SPLIT
            if self.cfg.get("boost", True):
                flags |= wire.FLAG_BOOST
            if self.params_dirty:
                self.params_dirty = False
                nr = self.cfg["nr"]
                self.helper.set_passes(nr["pass_params"][:int(nr.get("passes", 1))])
            seq = self.helper.submit(w, h, wire.FORMATS.get(fmt_name, wire.FMT_BGRX8), flags, self.cfg["nr"],
                                     slot=slot, wipe=float(self.cfg.get("wipe", 0.5)))
            # ...then show frame N
            if inflight:
                finish(inflight)
            inflight = (seq, slot, w, h)
            slot = (slot + 1) % self.shm.slots

            now = time.monotonic()
            if now - t_last >= 1.0 and last_msg is not None:
                m = last_msg
                span = now - t_last
                self.stats["fps"] = frames / span
                cap_fps = (self.latest.arrived - arrived_last) / span
                n = max(frames, 1)
                draw = self.present.stats
                self._say("NR %s | output %.1f fps | capture %.1f fps | drawn %.1f fps | picture change %.2f/255 "
                          "| %d pass(es) | %dx%d | %s | %s\n"
                          "per frame: copy-in %.1f ms, motion %.1f ms (%s), waiting for NR %.1f ms "
                          "(helper %.1f, gpu %.1f), copy-out %.1f ms, draw %.1f ms" % (
                              "on" if self.enabled else "off", self.stats["fps"], cap_fps,
                              draw["draws"] / span, m["f"][4], int(self.cfg["nr"].get("passes", 1)), w, h,
                              self.variant, "boost" if self.cfg.get("boost", True) else "full-size network",
                              acc["in"] / n, acc["motion"] / n,
                              "on" if self.motion.enabled else "off", acc["wait"] / n, m["f"][3], m["f"][1],
                              acc["out"] / n, draw["ms"] / max(draw["draws"], 1)))
                if self.cfg.get("fps_overlay", True):
                    GLib.idle_add(self.present.set_fps_text, "NR %.0f fps" % self.stats["fps"])
                else:
                    GLib.idle_add(self.present.set_fps_text, "")
                frames, t_last, arrived_last = 0, now, self.latest.arrived
                acc = dict.fromkeys(acc, 0.0)
                draw["draws"], draw["ms"] = 0, 0.0

    def set_enabled(self, on):
        self.enabled = on
        self._say("NR switched %s" % ("on" if on else "off"))
        if on:
            self.motion.reset()
        elif self.present and self.present.visible:
            GLib.idle_add(self.present.hide)     # hide at once, not at the next captured frame
            self.stalled = True

    def stop(self):
        self.stop_evt.set()
        if self.thread:
            self.thread.join(3)
        if self.gst:
            self.gst.stop()
        if self.helper:
            self.helper.close()
        if self.portal:
            self.portal.close()
        if self.shm:
            self.shm.close()
        if self.present:
            self.present.destroy()
        if self.kwin_script:
            kwin.unload(self.kwin_script)
            self.kwin_script = None


class NeuralLinxApp(Gtk.Application):
    def __init__(self, profile_name="auto", variant=None, fake=False):
        super().__init__(application_id="io.github.neurallinx.NeuralLinx")
        self.cfg = config.load()
        if fake:
            self.cfg["launch"]["mode"] = "fake"
        self.profile_name = profile_name or self.cfg.get("profile", "auto")
        self.variant_arg = variant
        self.engine = None
        self.panel = None
        self.hotkey = None
        self._save_src = 0

    # -- panel
    def do_activate(self):
        if self.panel:
            self.panel.present()
            return
        icons = os.path.join(paths.ROOT, "assets", "icons")
        if os.path.isdir(icons):
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(icons)
        Gtk.Window.set_default_icon_name(hotkeys.APP_ID)
        self.panel = Gtk.ApplicationWindow(application=self, title="NeuralLinx")
        self.panel.set_default_size(560, 760)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=14, margin_bottom=14,
                      margin_start=14, margin_end=14)
        self.panel.set_child(box)

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Neural rendering", hexpand=True, xalign=0))
        self.switch = Gtk.Switch(active=bool(self.cfg.get("start_enabled", True)))
        self.switch.connect("notify::active", self._on_switch)
        row.append(self.switch)
        box.append(row)

        nr = self.cfg["nr"]
        self.all_looks = looks.load_all()
        self._applying = False

        # look
        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Look", hexpand=True, xalign=0))
        self.look_ids = list(self.all_looks) + ["custom"]
        self.look_dd = Gtk.DropDown.new_from_strings([l["name"] for l in self.all_looks.values()] + ["Custom"])
        self.look_dd.set_selected(self.look_ids.index(nr.get("look")) if nr.get("look") in self.look_ids
                                  else len(self.look_ids) - 1)
        self.look_dd.connect("notify::selected", self._on_look)
        row.append(self.look_dd)
        box.append(row)
        self.look_desc = Gtk.Label(xalign=0, wrap=True)
        self.look_desc.add_css_class("dim-label")
        box.append(self.look_desc)
        row = Gtk.Box(spacing=8)
        reset = Gtk.Button(label="Reset to baseline (Natural)")
        reset.connect("clicked", self._on_reset_baseline)
        row.append(reset)
        self.look_name = Gtk.Entry(placeholder_text="Name for your look", hexpand=True)
        row.append(self.look_name)
        save = Gtk.Button(label="Save look")
        save.connect("clicked", self._on_save_look)
        row.append(save)
        self.delete_btn = Gtk.Button(label="Delete")
        self.delete_btn.connect("clicked", self._on_delete_look)
        row.append(self.delete_btn)
        box.append(row)

        # model preset + pass count
        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Model preset", hexpand=True, xalign=0))
        self.preset_dd = Gtk.DropDown.new_from_strings([looks.PRESET_NAMES[i] for i in range(4)])
        self.preset_dd.set_selected(max(0, min(3, int(nr.get("preset", 0)))))
        self.preset_dd.connect("notify::selected", self._on_preset)
        row.append(self.preset_dd)
        row.append(Gtk.Label(label="Passes"))
        self.passes_spin = Gtk.SpinButton.new_with_range(1, wire.MAX_PASSES, 1)
        self.passes_spin.set_value(int(nr.get("passes", 1)))
        self.passes_spin.connect("value-changed", self._on_passes)
        row.append(self.passes_spin)
        box.append(row)

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Same settings for all passes", hexpand=True, xalign=0))
        self.link_sw = Gtk.Switch(active=bool(nr.get("link_passes", True)))
        self.link_sw.connect("notify::active", self._on_link)
        row.append(self.link_sw)
        box.append(row)

        # one tab per pass
        self.pass_tabs = Gtk.Notebook()
        box.append(self.pass_tabs)
        self._build_pass_tabs()
        self._show_look_desc()

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Boost (NR on a smaller frame, its change added at full sharpness)",
                             hexpand=True, xalign=0, wrap=True))
        bs = Gtk.Switch(active=bool(self.cfg.get("boost", True)), valign=Gtk.Align.CENTER)
        bs.connect("notify::active", self._on_cfg_switch, "boost")
        row.append(bs)
        box.append(row)

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Before / after wipe", xalign=0))
        sv = Gtk.Switch(active=bool(self.cfg.get("split")), valign=Gtk.Align.CENTER)
        sv.connect("notify::active", self._on_split)
        row.append(sv)
        wipe = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.05, 0.95, 0.01)
        wipe.set_hexpand(True)
        wipe.set_value(float(self.cfg.get("wipe", 0.5)))
        wipe.connect("value-changed", self._on_wipe)
        row.append(wipe)
        box.append(row)

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="NR frame limit", hexpand=True, xalign=0))
        self.limit_steps = [0, 30, 45, 60, 90, 120]
        lim = Gtk.DropDown.new_from_strings(["No limit"] + ["%d fps" % v for v in self.limit_steps[1:]])
        cur = int(self.cfg.get("max_fps") or 0)
        lim.set_selected(self.limit_steps.index(cur) if cur in self.limit_steps else 0)
        lim.connect("notify::selected", self._on_limit)
        row.append(lim)
        row.append(Gtk.Label(label="fps counter"))
        fc = Gtk.Switch(active=bool(self.cfg.get("fps_overlay", True)), valign=Gtk.Align.CENTER)
        fc.connect("notify::active", self._on_cfg_switch, "fps_overlay")
        row.append(fc)
        box.append(row)

        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label="Network size (lower = faster)", hexpand=True, xalign=0))
        self.scaling = Gtk.DropDown.new_from_strings(["%d%%" % (v * 100) for v in SCALING_STEPS])
        cur = min(range(len(SCALING_STEPS)), key=lambda i: abs(SCALING_STEPS[i] - float(nr["scaling_ratio"])))
        self.scaling.set_selected(cur)
        self.scaling.connect("notify::selected", self._on_scaling)
        row.append(self.scaling)
        box.append(row)

        self.status = Gtk.Label(label="Starting...", xalign=0, wrap=True, selectable=True, vexpand=True, yalign=0)
        box.append(self.status)

        row = Gtk.Box(spacing=8)
        b = Gtk.Button(label="Choose another source")
        b.connect("clicked", self._on_repick)
        row.append(b)
        shot = Gtk.Button(label="Screenshot")
        shot.connect("clicked", self._screenshot)
        row.append(shot)
        q = Gtk.Button(label="Quit")
        q.connect("clicked", lambda *_: self.quit())
        row.append(q)
        box.append(row)
        self.panel.connect("close-request", lambda *_: (self.quit(), False)[1])
        self.panel.present()

        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self._on_sigusr1)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (self.quit(), False)[1])
        try:
            with open(paths.PIDFILE, "w") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass
        GLib.idle_add(self._start_hotkey_then_engine)

    def _set_status(self, text):
        if self.panel:
            self.status.set_label(text)
        self._log(text)
        return False

    def _log(self, text):
        try:
            paths.ensure_dirs()
            with open(os.path.join(paths.LOGS, "panel.log"), "a", encoding="utf-8") as f:
                f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
        except OSError:
            pass

    def _start_hotkey_then_engine(self):
        # Registration has to be the first portal call on this connection (capture uses the portal too).
        hotkeys.ensure_desktop_file(paths.ROOT)
        hotkeys.register_app()
        keys = dict(self.cfg.get("hotkeys") or {})
        if not keys and self.cfg.get("hotkey"):
            keys = {"toggle-nr": self.cfg["hotkey"]}
        if keys:
            try:
                self.hotkey = hotkeys.GlobalHotkey(self._on_hotkey, keys)
                bound = self.hotkey.start()
                self.panel.set_title("NeuralLinx  -  toggle: %s" % (bound.get("toggle-nr") or "?"))
                self._log("hotkeys: asked for %r, the desktop bound %r" % (keys, bound))
            except Exception as e:  # noqa: BLE001
                self.hotkey = None
                self._set_status("No global hotkeys (%s). Bind './neurallinx.sh toggle' to a key in "
                                 "System Settings > Keyboard > Shortcuts instead." % e)
        self._start_engine()
        return False

    def _on_hotkey(self, sid="toggle-nr"):
        self._log("hotkey pressed: %s" % sid)
        action = {"toggle-nr": self._toggle, "toggle-panel": self._toggle_panel, "screenshot": self._screenshot,
                  "network-down": lambda: self._step_network(-1), "network-up": lambda: self._step_network(1)}
        if sid in action:
            GLib.idle_add(action[sid])

    def _toggle_panel(self):
        self.panel.set_visible(not self.panel.get_visible())
        return False

    def _step_network(self, d):
        i = max(0, min(len(SCALING_STEPS) - 1, self.scaling.get_selected() + d))
        self.scaling.set_selected(i)             # -> _on_scaling
        self._set_status("Network size %d%%" % (SCALING_STEPS[i] * 100))
        return False

    def _screenshot(self, *_):
        out = self.engine.last_output if self.engine else None
        if not out:
            self._set_status("Screenshot: no processed frame yet")
            return False
        data, w, h = out
        folder = os.path.expanduser(self.cfg.get("screenshot_dir") or "~/Pictures/NeuralLinx")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "neurallinx-%s.png" % time.strftime("%Y%m%d-%H%M%S"))
        tex = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(data), w * 4)
        ok = tex.save_to_png(path)
        self._set_status(("Screenshot saved: %s" % path) if ok else "Screenshot failed (%s)" % path)
        return False

    def _toggle(self):
        self.switch.set_active(not self.switch.get_active())
        return False

    def _start_engine(self):
        try:
            prof = profiles.get(self.profile_name)
            variant = self.variant_arg or selftest.preferred_variant(self.cfg)
            if not variant:
                raise RuntimeError("no NR runtime in payload/nr")
            self._set_status("Profile: %s (%s). Choose what to capture..." % (prof["name"], prof.get("status", "")))
            self.engine = Engine(self, self.cfg, prof, variant, self._set_status)
            self.engine.on_feedback = lambda: (self.switch.set_active(False), False)[1]
            self.engine.start()
        except Exception as e:  # noqa: BLE001
            self._set_status("Could not start: %s" % e)
            if self.engine:
                self.engine.stop()
                self.engine = None
        return False

    def _on_switch(self, sw, _p):
        if self.engine:
            self.engine.set_enabled(sw.get_active())
        self.cfg["start_enabled"] = sw.get_active()
        self._queue_save()

    def _on_sigusr1(self):
        self.switch.set_active(not self.switch.get_active())
        return True

    # -- looks and per-pass settings
    PASS_SLIDERS = (("intensity", "Intensity", 0.0, 1.0, 0.05),
                    ("local_tone", "Local tone", 0.0, 1.0, 0.05),
                    ("local_structure", "Local structure", 0.0, 1.0, 0.05),
                    ("skin_structure", "Character intensity (-1 = runtime default)", -1.0, 1.0, 0.05))

    def _build_pass_tabs(self):
        nr = self.cfg["nr"]
        while self.pass_tabs.get_n_pages():
            self.pass_tabs.remove_page(-1)
        linked = bool(nr.get("link_passes", True))
        for i in range(1 if linked else int(nr["passes"])):
            p = nr["pass_params"][i]
            grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8, margin_bottom=8,
                           margin_start=8, margin_end=8)
            row = Gtk.Box(spacing=10)
            row.append(Gtk.Label(label="Style", hexpand=True, xalign=0))
            dd = Gtk.DropDown.new_from_strings(["%s (%d)" % (looks.STYLE_NAMES[k], k) for k in range(3)])
            dd.set_selected(max(0, min(2, int(p["style"]))))
            dd.connect("notify::selected", self._on_pass_style, i)
            row.append(dd)
            grid.append(row)
            for key, label, lo, hi, step in self.PASS_SLIDERS:
                grid.append(Gtk.Label(label=label, xalign=0))
                sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
                sc.set_value(float(p[key]))
                sc.set_draw_value(True)
                sc.connect("value-changed", self._on_pass_value, i, key)
                grid.append(sc)
            row = Gtk.Box(spacing=10)
            row.append(Gtk.Label(label="Character mask (automatic)", hexpand=True, xalign=0))
            sw = Gtk.Switch(active=bool(p["automask"]))
            sw.connect("notify::active", self._on_pass_mask, i)
            row.append(sw)
            grid.append(row)
            self.pass_tabs.append_page(grid, Gtk.Label(
                label=("All %d passes" % int(nr["passes"])) if linked else "Pass %d" % (i + 1)))

    def _show_look_desc(self):
        look = self.all_looks.get(self.cfg["nr"].get("look"))
        if hasattr(self, "delete_btn"):
            self.delete_btn.set_sensitive(bool(look and look.get("user")))
        self.look_desc.set_label(look.get("description", "") if look else
                                 "Custom: your own settings. Pick a look to start from one of the presets.")

    def _changed(self, to_custom=True):
        """Any edit: mark the look Custom, tell the engine, save soon."""
        nr = self.cfg["nr"]
        if nr.get("link_passes", True):
            looks.link(nr)                     # one set of settings for every pass
        looks.sync_first_pass(nr)
        if to_custom and not self._applying and nr.get("look") != "custom":
            nr["look"] = "custom"
            self._applying = True
            self.look_dd.set_selected(len(self.look_ids) - 1)
            self._applying = False
            self._show_look_desc()
        if self.engine:
            self.engine.params_dirty = True
        self._queue_save()

    def _on_look(self, dd, _p):
        if self._applying:
            return
        lid = self.look_ids[dd.get_selected()]
        if lid == "custom":
            self.cfg["nr"]["look"] = "custom"
            self._show_look_desc()
            self._queue_save()
            return
        self._applying = True
        looks.apply(self.cfg["nr"], self.all_looks[lid])
        self.preset_dd.set_selected(int(self.cfg["nr"]["preset"]))
        self.passes_spin.set_value(int(self.cfg["nr"]["passes"]))
        self.link_sw.set_active(bool(self.cfg["nr"].get("link_passes", True)))
        self._build_pass_tabs()
        self._applying = False
        self._show_look_desc()
        self._changed(to_custom=False)

    def _on_reset_baseline(self, *_):
        if looks.BASELINE in self.look_ids:
            self.look_dd.set_selected(self.look_ids.index(looks.BASELINE))
            self._on_look(self.look_dd, None)      # re-apply even if it is already selected

    def _on_link(self, sw, _p):
        if self._applying:
            return
        nr = self.cfg["nr"]
        was_same = looks.all_same(nr["pass_params"][:int(nr["passes"])])
        nr["link_passes"] = sw.get_active()
        # Linking copies pass 1's settings to every pass; unlinking keeps them, ready to edit one by one.
        self._changed(to_custom=sw.get_active() and not was_same)
        self._build_pass_tabs()

    def _on_preset(self, dd, _p):
        if self._applying:
            return
        self.cfg["nr"]["preset"] = int(dd.get_selected())
        self._changed()

    def _on_passes(self, spin):
        if self._applying:
            return
        nr = self.cfg["nr"]
        n = int(spin.get_value())
        while len(nr["pass_params"]) < n:            # a new pass starts as a copy of the last one
            nr["pass_params"].append(dict(nr["pass_params"][-1]))
        nr["passes"] = n
        self._changed()                         # (links the new pass first when linked)
        self._build_pass_tabs()

    def _on_pass_style(self, dd, _p, i):
        self.cfg["nr"]["pass_params"][i]["style"] = int(dd.get_selected())
        self._changed()

    def _on_pass_value(self, scale, i, key):
        self.cfg["nr"]["pass_params"][i][key] = round(scale.get_value(), 2)
        self._changed()

    def _on_pass_mask(self, sw, _p, i):
        self.cfg["nr"]["pass_params"][i]["automask"] = sw.get_active()
        self._changed()

    def _on_cfg_switch(self, sw, _p, key):
        self.cfg[key] = sw.get_active()
        self._queue_save()

    def _on_wipe(self, scale):
        self.cfg["wipe"] = round(scale.get_value(), 3)
        self._queue_save()

    def _on_limit(self, dd, _p):
        self.cfg["max_fps"] = self.limit_steps[dd.get_selected()]
        self._queue_save()

    def _reload_looks(self, select=None):
        self.all_looks = looks.load_all()
        self.look_ids = list(self.all_looks) + ["custom"]
        self._applying = True
        self.look_dd.set_model(Gtk.StringList.new([l["name"] for l in self.all_looks.values()] + ["Custom"]))
        sel = select or self.cfg["nr"].get("look")
        self.look_dd.set_selected(self.look_ids.index(sel) if sel in self.look_ids else len(self.look_ids) - 1)
        self._applying = False
        self._show_look_desc()

    def _on_save_look(self, *_):
        name = self.look_name.get_text().strip()
        if not name:
            self._set_status("Type a name for the look first")
            return
        lid = looks.save_user(name, self.cfg["nr"])
        self.cfg["nr"]["look"] = lid
        self.look_name.set_text("")
        self._reload_looks(lid)
        self._queue_save()
        self._set_status("Saved look \"%s\"" % name)

    def _on_delete_look(self, *_):
        lid = self.cfg["nr"].get("look", "")
        if not looks.delete_user(lid):
            self._set_status("Only looks you saved can be deleted")
            return
        self.cfg["nr"]["look"] = "custom"
        self._reload_looks("custom")
        self._queue_save()
        self._set_status("Look deleted; your settings stay as Custom")

    def _on_split(self, sw, _p):
        self.cfg["split"] = sw.get_active()
        self._queue_save()

    def _on_scaling(self, dd, _p):
        self.cfg["nr"]["scaling_ratio"] = SCALING_STEPS[dd.get_selected()]
        self._queue_save()

    def _on_repick(self, *_):
        if self.engine:
            self.engine.stop()
            self.engine = None
        try:
            prof_id = profiles.get(self.profile_name)["id"]
        except (KeyError, StopIteration):
            prof_id = None
        self.cfg.setdefault("restore_tokens", {}).pop(prof_id, None)
        config.save(self.cfg)
        GLib.idle_add(self._start_engine)

    def _queue_save(self):
        if self._save_src:
            GLib.source_remove(self._save_src)
        self._save_src = GLib.timeout_add(600, self._save_now)

    def _save_now(self):
        self._save_src = 0
        config.save(self.cfg)
        return False

    def do_shutdown(self):
        if self.hotkey:
            self.hotkey.close()
        if self.engine:
            self.engine.stop()
        try:
            os.unlink(paths.PIDFILE)
        except OSError:
            pass
        Gtk.Application.do_shutdown(self)
