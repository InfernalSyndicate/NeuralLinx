"""Showing the processed frames.

Kinds
  layer-shell        a click-through, always-on-top overlay covering one output (wlr-layer-shell:
                     KDE Plasma 6, Hyprland, Sway, niri, COSMIC). Input goes straight to the game below.
  fullscreen-window  an ordinary fullscreen window on a chosen output (GNOME, X11, or a second monitor).
  window             a normal resizable preview window.

gtk4-layer-shell must be loaded before libwayland; the ./neurallinx launcher sets LD_PRELOAD for that.
"""
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402
except (ValueError, ImportError):
    LayerShell = None

try:
    gi.require_foreign("cairo")
    import cairo
except (ImportError, ValueError):
    cairo = None


# NR's output alpha is not guaranteed to be 255, and the overlay window is transparent: use the
# "alpha ignored" format where GTK has it (4.14+), otherwise the frames' alpha is forced in the helper.
OUT_FORMAT = getattr(Gdk.MemoryFormat, "R8G8B8X8", Gdk.MemoryFormat.R8G8B8A8)
# (the overlay's opacity, not the texture format, keeps the surface from being treated as opaque)


def layer_shell_usable():
    return LayerShell is not None and LayerShell.is_supported()


def monitors():
    disp = Gdk.Display.get_default()
    lst = disp.get_monitors()
    return [lst.get_item(i) for i in range(lst.get_n_items())]


def monitor_at(x, y, w, h):
    """The connector name of the monitor at this position (portal coordinates are logical pixels)."""
    best = None
    for m in monitors():
        g = m.get_geometry()
        if (g.x, g.y) == (x, y):
            return m.get_connector()
        if g.x <= x < g.x + g.width and g.y <= y < g.y + g.height:
            best = m.get_connector()
    return best


def monitor_by_name(name):
    mons = monitors()
    if not name or name == "auto":
        return mons[0] if mons else None
    for m in mons:
        if m.get_connector() == name or (m.get_model() or "") == name:
            return m
    return None


class Presenter:
    def __init__(self, app, kind="layer-shell", monitor="auto", click_through=False):
        self.kind = kind
        if kind == "layer-shell" and not layer_shell_usable():
            raise RuntimeError("layer-shell is not available here (install gtk4-layer-shell, or this compositor "
                               "does not support it - GNOME does not): use a profile with a fullscreen-window presenter")
        self.monitor = monitor_by_name(monitor)
        self.win = Gtk.ApplicationWindow(application=app, title="NeuralLinx output")
        self.pic = Gtk.Picture()
        self.pic.set_can_shrink(True)
        try:
            self.pic.set_content_fit(Gtk.ContentFit.FILL if kind == "layer-shell" else Gtk.ContentFit.CONTAIN)
        except AttributeError:
            self.pic.set_keep_aspect_ratio(kind != "layer-shell")
        # the frames, with a small frame counter in the top-left corner on top of them
        self.layers = Gtk.Overlay()
        self.layers.set_child(self.pic)
        self.fps_label = Gtk.Label(label="", halign=Gtk.Align.START, valign=Gtk.Align.START,
                                   margin_top=12, margin_start=12)
        self.fps_label.add_css_class("neurallinx-fps")
        self.fps_label.set_visible(False)
        self.layers.add_overlay(self.fps_label)
        self.win.set_child(self.layers)
        self.win.set_decorated(kind == "window")
        self.click_through = kind == "layer-shell" or click_through
        if kind in ("layer-shell", "fullscreen-window"):
            # A surface the compositor knows is opaque and fullscreen makes the game below count as
            # hidden: KWin and others then throttle its frame callbacks and the game (and with it the
            # capture) drops to a few fps. A transparent background keeps GTK from declaring an
            # opaque region; the frames themselves still cover the game.
            # The picture is drawn at 99.6% opacity on purpose: a surface the compositor sees as opaque
            # hides all damage below it, so KWin stops repainting the monitor and its screencast stops
            # delivering frames - the screen freezes on the last one.
            rule = ("window.neurallinx-overlay, window.neurallinx-overlay > * { background: transparent; box-shadow: none; } "
                    "window.neurallinx-overlay picture { opacity: 0.996; } "
                    "label.neurallinx-fps { background: rgba(0,0,0,0.55); color: #f2f2f2; padding: 3px 8px; "
                    "border-radius: 6px; font-weight: bold; font-size: 13px; }")
            css = Gtk.CssProvider()
            if hasattr(css, "load_from_string"):          # GTK >= 4.12
                css.load_from_string(rule)
            else:
                css.load_from_data(rule.encode(), -1)
            add = getattr(Gtk, "style_context_add_provider_for_display", None) or \
                Gtk.StyleContext.add_provider_for_display
            add(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.win.add_css_class("neurallinx-overlay")
        self.stats = {"draws": 0, "ms": 0.0}
        if kind == "layer-shell":
            LayerShell.init_for_window(self.win)
            LayerShell.set_namespace(self.win, "neurallinx")
            LayerShell.set_layer(self.win, LayerShell.Layer.OVERLAY)
            for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
                LayerShell.set_anchor(self.win, edge, True)
            LayerShell.set_exclusive_zone(self.win, -1)
            LayerShell.set_keyboard_mode(self.win, LayerShell.KeyboardMode.NONE)
            if self.monitor is not None:
                LayerShell.set_monitor(self.win, self.monitor)
            self.win.connect("realize", self._click_through)
            self.win.connect("map", self._click_through)
        elif kind == "fullscreen-window":
            if self.click_through:
                self.win.connect("realize", self._click_through)
                self.win.connect("map", self._click_through)
            if self.monitor is not None:
                self.win.fullscreen_on_monitor(self.monitor)
            else:
                self.win.fullscreen()
        else:
            self.win.set_default_size(1280, 720)
        self.visible = False
        self.pending = None

    def _click_through(self, *_):
        surf = self.win.get_surface()
        if surf is not None and cairo is not None:
            surf.set_input_region(cairo.Region())

    def output_name(self):
        return self.monitor.get_connector() if self.monitor is not None else ""

    def show(self):
        if not self.visible:
            self.win.present()
            self.visible = True

    def hide(self):
        if self.visible:
            self.win.set_visible(False)
            self.visible = False

    def set_fps_text(self, text):
        """Main thread. Empty text hides the counter."""
        self.fps_label.set_label(text)
        self.fps_label.set_visible(bool(text))
        return False

    def submit(self, data, w, h):
        """Called from any thread with RGBA8 bytes; only the newest pending frame is drawn."""
        first = self.pending is None
        self.pending = (data, w, h)
        if first:
            GLib.idle_add(self._draw)

    def _draw(self):
        item, self.pending = self.pending, None
        if item is None:
            return False
        data, w, h = item
        t0 = time.perf_counter()
        tex = Gdk.MemoryTexture.new(w, h, OUT_FORMAT, GLib.Bytes.new(data), w * 4)
        self.pic.set_paintable(tex)
        self.stats["draws"] += 1
        self.stats["ms"] += (time.perf_counter() - t0) * 1000
        return False

    def destroy(self):
        self.win.destroy()
