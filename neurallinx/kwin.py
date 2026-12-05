"""KDE Plasma: hide NeuralLinx's own windows from screen capture with a small KWin script.

A window rule cannot target a layer-shell overlay (it has no title), and only a layer-shell
overlay stays above a fullscreen game. KWin's scriptable Window object has an
`excludeFromCapture` property (Plasma 6.6+), so NeuralLinx loads a script that sets it on
this process's overlay (the window without a title - the control panel stays capturable, so it
remains visible through the overlay), then unloads the script when it exits.
"""
import os
import tempfile

from gi.repository import Gio, GLib

KWIN = "org.kde.KWin"
SCRIPTING_PATH = "/Scripting"
SCRIPTING = "org.kde.kwin.Scripting"
PLUGIN = "neurallinx-exclude-from-capture"

SCRIPT = """// Loaded by NeuralLinx; unloaded when it exits.
const PID = %d;
function mark(w) {
    try {
        // Only the overlay. The control panel stays in the capture: the overlay covers it on
        // screen, so it must be visible in the processed image. KWin reports a layer-shell surface
        // with an unknown namespace as a NORMAL window, so tell them apart by title: the overlay has
        // none (layer-shell sends no title) or "NeuralLinx output"; the panel's starts "NeuralLinx".
        const cap = String(w ? (w.captionNormal || w.caption || "") : "");
        const isOverlay = cap === "" || cap.indexOf("NeuralLinx output") === 0;
        if (w && w.pid === PID && isOverlay && !w.excludeFromCapture) {
            w.excludeFromCapture = true;
            print("neurallinx: excluded from capture: " + (w.caption || w.resourceClass || "window"));
        }
    } catch (e) {
        print("neurallinx: " + e);
    }
}
const seen = workspace.windowList ? workspace.windowList() : [];
for (let i = 0; i < seen.length; i++) mark(seen[i]);
const stack = workspace.stackingOrder || [];
for (let i = 0; i < stack.length; i++) mark(stack[i]);
workspace.windowAdded.connect(mark);
"""


class KWinError(RuntimeError):
    pass


def _call(method, args, reply="()"):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        return bus.call_sync(KWIN, SCRIPTING_PATH, SCRIPTING, method, args, GLib.VariantType(reply),
                             Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error as e:
        raise KWinError("KWin scripting: %s failed (%s)" % (method, e.message))


def exclude_own_windows(pid=None):
    """Load and start the script. Returns its file path (keep it until unload)."""
    pid = pid or os.getpid()
    unload()                                       # a stale copy from a crashed run
    fd, path = tempfile.mkstemp(prefix="neurallinx-kwin-", suffix=".js")
    with os.fdopen(fd, "w") as f:
        f.write(SCRIPT % pid)
    _call("loadScript", GLib.Variant("(ss)", (path, PLUGIN)), "(i)")
    _call("start", None)
    return path


def unload(path=None):
    try:
        _call("unloadScript", GLib.Variant("(s)", (PLUGIN,)), "(b)")
    except KWinError:
        pass
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
