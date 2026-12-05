"""A global hotkey through the xdg-desktop-portal GlobalShortcuts interface.

Wayland gives no app a global keyboard grab; the portal asks the desktop to bind the key
instead (KDE Plasma, Hyprland, GNOME 48+). The first time, the desktop shows a dialog to
confirm or change the key; after that it is remembered for this app id.

Fallback where the portal has no GlobalShortcuts: bind `neurallinx.sh toggle` to a key in
the desktop's own shortcut settings.
"""
import os

from gi.repository import Gio, GLib

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.GlobalShortcuts"
REQUEST = "org.freedesktop.portal.Request"
SHORTCUT_ID = "toggle-nr"
DESCRIPTIONS = {
    "toggle-nr": "Toggle NeuralLinx neural rendering",
    "toggle-panel": "Show / hide the NeuralLinx panel",
    "screenshot": "NeuralLinx screenshot of the processed picture",
    "network-down": "NeuralLinx: smaller network (faster)",
    "network-up": "NeuralLinx: larger network (sharper)",
}


APP_ID = "io.github.neurallinx.NeuralLinx"


class HotkeyError(RuntimeError):
    pass


def install_icons(root):
    """Copy the app icon into the user's icon theme (hicolor), so menus and dialogs show it."""
    import shutil
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    src_root = os.path.join(root, "assets", "icons", "hicolor")
    if not os.path.isdir(src_root):
        return
    for size in os.listdir(src_root):
        src = os.path.join(src_root, size, "apps", APP_ID + ".png")
        dst_dir = os.path.join(data, "icons", "hicolor", size, "apps")
        dst = os.path.join(dst_dir, APP_ID + ".png")
        try:
            if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src):
                os.makedirs(dst_dir, exist_ok=True)
                shutil.copyfile(src, dst)
        except OSError:
            pass


def ensure_desktop_file(root):
    """The desktop names, and remembers, a portal shortcut by the app's .desktop file."""
    apps = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
    path = os.path.join(apps, APP_ID + ".desktop")
    install_icons(root)
    launcher = os.path.join(root, "neurallinx.sh")
    text = ("[Desktop Entry]\nType=Application\nName=NeuralLinx\nComment=DLSS neural rendering over your games\n"
            "Exec=\"%s\" run\nPath=%s\nIcon=%s\nTerminal=false\nCategories=Game;Graphics;\n"
            "StartupWMClass=%s\nActions=toggle;\n\n[Desktop Action toggle]\nName=Toggle neural rendering\n"
            "Exec=\"%s\" toggle\n" % (launcher, root, APP_ID, APP_ID, launcher))
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return path
    except OSError:
        pass
    os.makedirs(apps, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:      # (re)written when the project moves or changes
        f.write(text)
    return path


def register_app():
    """Tell xdg-desktop-portal which app this un-sandboxed process is. Must be the first portal
    call on the connection; harmless where the Registry interface does not exist."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        bus.call_sync(PORTAL_BUS, PORTAL_PATH, "org.freedesktop.host.portal.Registry", "Register",
                      GLib.Variant("(sa{sv})", (APP_ID, {})), None, Gio.DBusCallFlags.NONE, 2000, None)
        return True
    except GLib.Error:
        return False


class GlobalHotkey:
    """Several shortcuts in one portal session. `bindings` maps shortcut id -> preferred trigger;
    on_activate(id) is called when one fires."""

    def __init__(self, on_activate, bindings):
        if isinstance(bindings, str):                       # older single-key form
            bindings = {SHORTCUT_ID: bindings}
        self.on_activate = on_activate
        self.bindings = {k: v for k, v in bindings.items() if v}
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.session = None
        self._n = 0
        self._sub = None
        self.bound = {}             # id -> trigger the desktop reports

    def _token(self):
        self._n += 1
        return "nlxkey%d_%d" % (os.getpid(), self._n)

    def _request(self, method, build, timeout_s=120):
        token = self._token()
        path = "%s/request/%s/%s" % (PORTAL_PATH, self.sender, token)
        result, loop = {}, GLib.MainLoop()

        def on_response(_c, _s, _p, _i, _sig, params):
            result["code"], result["results"] = params.unpack()
            loop.quit()

        sub = self.bus.signal_subscribe(PORTAL_BUS, REQUEST, "Response", path, None,
                                        Gio.DBusSignalFlags.NO_MATCH_RULE, on_response)
        try:
            self.bus.call_sync(PORTAL_BUS, PORTAL_PATH, IFACE, method, build(token), None,
                               Gio.DBusCallFlags.NONE, -1, None)
            GLib.timeout_add_seconds(timeout_s, lambda: (loop.quit(), False)[1])
            loop.run()
        except GLib.Error as e:
            raise HotkeyError("the desktop portal has no global shortcuts (%s)" % e.message)
        finally:
            self.bus.signal_unsubscribe(sub)
        if result.get("code") != 0:
            raise HotkeyError("%s was not accepted (portal response %s)" % (method, result.get("code")))
        return result["results"]

    def start(self):
        """Create the session, bind the key, listen. Returns the trigger the desktop reports."""
        res = self._request("CreateSession", lambda t: GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", t),
            "session_handle_token": GLib.Variant("s", self._token())},)))
        self.session = res["session_handle"]
        shortcuts = [(sid, {
            "description": GLib.Variant("s", DESCRIPTIONS.get(sid, sid)),
            "preferred_trigger": GLib.Variant("s", trig)}) for sid, trig in self.bindings.items()]
        res = self._request("BindShortcuts", lambda t: GLib.Variant("(oa(sa{sv})sa{sv})", (
            self.session, shortcuts, "", {"handle_token": GLib.Variant("s", t)})))
        for sid, props in res.get("shortcuts", []):
            self.bound[sid] = props.get("trigger_description", "") or self.bindings.get(sid, "")
        self._sub = self.bus.signal_subscribe(PORTAL_BUS, IFACE, "Activated", PORTAL_PATH, None,
                                              Gio.DBusSignalFlags.NONE, self._on_activated)
        return self.bound

    def _on_activated(self, _c, _s, _p, _i, _sig, params):
        session, sid = params.unpack()[:2]
        # Some portal versions report the session path differently; the shortcut ids are ours alone.
        if sid in self.bindings and (session == self.session or not self.session):
            self.on_activate(sid)

    def close(self):
        if self._sub is not None:
            self.bus.signal_unsubscribe(self._sub)
            self._sub = None
        if self.session:
            try:
                self.bus.call_sync(PORTAL_BUS, self.session, "org.freedesktop.portal.Session", "Close", None, None,
                                   Gio.DBusCallFlags.NONE, -1, None)
            except GLib.Error:
                pass
            self.session = None
