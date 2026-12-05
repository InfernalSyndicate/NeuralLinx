"""Frame capture on Linux.

Backends
  portal        xdg-desktop-portal ScreenCast -> PipeWire. Works on KDE, GNOME, Hyprland, wlroots.
                source "window" captures one window (the game) and is unaffected by our own overlay;
                source "monitor" captures a whole output (only safe when the overlay is on ANOTHER output).
  pipewire-node a PipeWire node by name, no portal - e.g. gamescope's own "gamescope" stream.

Each backend hands the newest frame to a callback as (bytes, width, height, fmt_name, stride).
"""
import os
import threading

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gio, GLib, Gst, GstVideo  # noqa: E402

Gst.init(None)

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"

SOURCE_MONITOR, SOURCE_WINDOW = 1, 2
CURSOR_HIDDEN, CURSOR_EMBEDDED = 1, 2
CAPS = "video/x-raw,format=(string){BGRx,BGRA,RGBx,RGBA}"


class CaptureError(RuntimeError):
    pass


class PortalSession:
    """One ScreenCast session. Blocking calls; run them from the GTK main thread (they spin a nested loop)."""

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self._n = 0
        self.session = None

    def _token(self):
        self._n += 1
        return "neurallinx%d_%d" % (os.getpid(), self._n)

    def _request(self, method, args_builder, timeout_s=300):
        """Call a portal method that answers through a Request object's Response signal."""
        token = self._token()
        path = "%s/request/%s/%s" % (PORTAL_PATH, self.sender, token)
        result = {}
        loop = GLib.MainLoop()

        def on_response(_conn, _sender, _path, _iface, _signal, params):
            code, results = params.unpack()
            result["code"], result["results"] = code, results
            loop.quit()

        sub = self.bus.signal_subscribe(PORTAL_BUS, REQUEST, "Response", path, None,
                                        Gio.DBusSignalFlags.NO_MATCH_RULE, on_response)
        try:
            self.bus.call_sync(PORTAL_BUS, PORTAL_PATH, SCREENCAST, method, args_builder(token), None,
                               Gio.DBusCallFlags.NONE, -1, None)
            GLib.timeout_add_seconds(timeout_s, lambda: (loop.quit(), False)[1])
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
        if "code" not in result:
            raise CaptureError("%s: the portal did not answer" % method)
        if result["code"] == 1:
            raise CaptureError("source selection was cancelled")
        if result["code"] != 0:
            raise CaptureError("%s failed (portal response %d)" % (method, result["code"]))
        return result["results"]

    def _prop(self, name):
        try:
            v = self.bus.call_sync(PORTAL_BUS, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (SCREENCAST, name)), None, Gio.DBusCallFlags.NONE, -1, None)
            return v.unpack()[0]
        except GLib.Error:
            return None

    def start(self, source="window", cursor="hidden", restore_token=""):
        """Ask the user for a source. Returns (node_id, pipewire_fd, new_restore_token, size)."""
        types = SOURCE_WINDOW if source == "window" else SOURCE_MONITOR
        avail = self._prop("AvailableSourceTypes") or 3
        if not (avail & types):
            raise CaptureError("this desktop's portal cannot capture a %s (available types: %d) - "
                               "pick another profile" % (source, avail))
        cmodes = self._prop("AvailableCursorModes") or 1
        cmode = CURSOR_EMBEDDED if cursor == "embedded" and cmodes & CURSOR_EMBEDDED else CURSOR_HIDDEN
        if not (cmodes & cmode):
            cmode = 1 if cmodes & 1 else 2

        res = self._request("CreateSession", lambda t: GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", t),
            "session_handle_token": GLib.Variant("s", self._token())},)))
        self.session = res["session_handle"]

        opts = {"handle_token": None, "types": GLib.Variant("u", types), "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", cmode)}
        if (self._prop("version") or 0) >= 4:
            opts["persist_mode"] = GLib.Variant("u", 2)
            if restore_token:
                opts["restore_token"] = GLib.Variant("s", restore_token)

        def sel_args(t):
            o = dict(opts)
            o["handle_token"] = GLib.Variant("s", t)
            return GLib.Variant("(oa{sv})", (self.session, o))
        self._request("SelectSources", sel_args)

        res = self._request("Start", lambda t: GLib.Variant("(osa{sv})", (self.session, "", {
            "handle_token": GLib.Variant("s", t)})))
        streams = res.get("streams") or []
        if not streams:
            raise CaptureError("the portal returned no stream")
        node_id, props = streams[0]
        size = tuple(props.get("size", (0, 0)))
        self.position = tuple(props["position"]) if "position" in props else None
        ret, fds = self.bus.call_with_unix_fd_list_sync(
            PORTAL_BUS, PORTAL_PATH, SCREENCAST, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fds.get(ret.unpack()[0])
        return node_id, fd, res.get("restore_token", ""), size

    def close(self):
        if self.session:
            try:
                self.bus.call_sync(PORTAL_BUS, self.session, "org.freedesktop.portal.Session", "Close", None, None,
                                   Gio.DBusCallFlags.NONE, -1, None)
            except GLib.Error:
                pass
            self.session = None


class GstCapture:
    """pipewiresrc -> appsink; calls on_frame(data, w, h, fmt, stride) from GStreamer's thread."""

    def __init__(self, on_frame, fd=None, node=None, target=None, max_fps=0):
        if fd is not None:
            src = "pipewiresrc fd=%d path=%s" % (fd, node)
        elif target:
            if not all(c.isalnum() or c in "-_.:" for c in str(target)):
                raise CaptureError("unexpected characters in the PipeWire target %r" % target)
            src = "pipewiresrc target-object=%s" % target
        else:
            raise CaptureError("nothing to capture")
        caps = CAPS
        if max_fps:
            # Variable rate up to max_fps; without this some compositors settle on 30 fps.
            caps += ",framerate=(fraction)0/1,max-framerate=(fraction)%d/1" % int(max_fps)
        desc = ("%s do-timestamp=true always-copy=true ! queue max-size-buffers=1 leaky=downstream "
                "! videoconvert ! %s ! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
                % (src, caps))
        self.pipeline = Gst.parse_launch(desc)
        self.sink = self.pipeline.get_by_name("sink")
        self.sink.connect("new-sample", self._on_sample)
        self.on_frame = on_frame
        self.error = None
        self._caps, self._info, self._fmt = None, None, None
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_error)
        bus.connect("message::eos", lambda *_: setattr(self, "error", "the capture stream ended"))

    def _on_error(self, _bus, msg):
        err, dbg = msg.parse_error()
        self.error = "%s (%s)" % (err.message, dbg)

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        caps = sample.get_caps()
        if caps is not self._caps:            # parse the caps only when they change
            self._caps = caps
            self._info = GstVideo.VideoInfo.new_from_caps(caps)
            self._fmt = caps.get_structure(0).get_value("format")
        # No copy here: at 120 fps capture most frames are never used. The engine copies the
        # buffer it actually takes (LatestFrame.take_bytes).
        self.on_frame(sample, self._info.width, self._info.height, self._fmt, self._info.stride[0])
        return Gst.FlowReturn.OK

    def start(self):
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise CaptureError("could not start the PipeWire capture (is gst-plugin-pipewire installed?)")

    def stop(self):
        self.pipeline.set_state(Gst.State.NULL)


class LatestFrame:
    """Keeps only the newest captured frame; the worker thread waits on it."""

    def __init__(self):
        self.cv = threading.Condition()
        self.frame = None
        self.serial = 0
        self.arrived = 0          # frames delivered by the capture, for the capture fps in the status line

    def put(self, data, w, h, fmt, stride):
        """`data` is bytes, or a Gst.Sample that is copied out only if the engine takes it."""
        with self.cv:
            self.frame = (data, w, h, fmt, stride)
            self.serial += 1
            self.arrived += 1
            self.cv.notify_all()

    def wait_newer(self, serial, timeout=0.5):
        """(serial, frame) for a frame newer than `serial`, or (serial, None) if none came in time."""
        with self.cv:
            if self.serial == serial:
                self.cv.wait(timeout)
            if self.serial == serial:
                return serial, None
            data, w, h, fmt, stride = self.frame
        if not isinstance(data, (bytes, bytearray, memoryview)):
            buf = data.get_buffer()                   # a Gst.Sample: copy this one frame now
            data = buf.extract_dup(0, buf.get_size())
        return self.serial, (data, w, h, fmt, stride)
